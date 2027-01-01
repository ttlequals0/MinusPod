"""Pattern service: scope hierarchy (podcast, network, global), match-based
promotion, and RSS network/DAI platform detection."""
import contextlib
import logging
import json
from datetime import datetime, timedelta

from config import (
    is_queued,
    PODCAST_TO_NETWORK_THRESHOLD,
    NETWORK_TO_GLOBAL_THRESHOLD,
    PROMOTION_SIMILARITY_THRESHOLD,
    SPONSOR_GLOBAL_THRESHOLD
)
from pattern_cleanup import auto_review_can_run
from text_pattern_matcher import TextPatternMatcher, max_read_length
from pattern_variants import derive_intro_outro, merge_variants, variants_for_pattern
from utils.pattern_merge import is_own, merge_refusal, merged_source
from utils.constants import (
    canonical_sponsor,
    is_sponsor_reasoning_rationale,
    LEARNING_MIN_CONFIDENCE,
    LEARNING_MIN_CONFIDENCE_LONG,
    LEARNING_LONG_DURATION_THRESHOLD,
    sanitize_sponsor_label,
)
from utils.text import collapse_whitespace, extract_text_from_segments, extract_timed_spans_in_range
from utils.pattern_scope import network_for_network_scope, pattern_passes_scope
from utils.platform_hosts import enclosure_urls, platform_for_urls
from utils.time import parse_iso_utc
from community_import_scope import (
    DISABLED_TIER_UNPLACEABLE, PatternRejected, PatternSkipped, ScopeLookups, disable_for_sync, reenable_fields, resolve_import_scope,
)
from community_text_rules import cap_received_variants, validate_pattern
from sponsor_normalize import get_or_create_known_sponsor
from brand_matchers import (
    find_foreign_sponsors,
    declared_sponsor_names_lower,
    count_brand_occurrences,
    get_sponsor_row_or_stub,
)

logger = logging.getLogger('podcast.patterns')

TRUST_ACTIVE_WINDOW_DAYS = 90
TRUST_STALE_WINDOW_DAYS = 365


def compute_pattern_trust(row: dict, now: datetime) -> str:
    """Trust tier for a pattern row: 'active' | 'unproven' | 'stale'.

    'stale' requires source == 'community' and every relevant timestamp
    older than TRUST_STALE_WINDOW_DAYS; local patterns are never 'stale'.
    """
    last_matched = parse_iso_utc(row.get('last_matched_at'))
    if last_matched is not None and now - last_matched <= timedelta(days=TRUST_ACTIVE_WINDOW_DAYS):
        return 'active'

    if row.get('source') != 'community':
        return 'unproven'

    candidates = [
        parse_iso_utc(row.get('community_last_confirmed_at')),
        parse_iso_utc(row.get('created_at')),
    ]
    parsed = [d for d in candidates if d is not None]
    if not parsed:
        return 'unproven'
    if now - max(parsed) > timedelta(days=TRUST_STALE_WINDOW_DAYS):
        return 'stale'
    return 'unproven'


def _splice_prefix(text: str, prefix: str) -> tuple[str, bool]:
    """Return (text-without-prefix, applied?), ignoring leading whitespace and case.

    An empty `prefix`, or one that does not start `text`, returns `text` unchanged.
    """
    if not prefix:
        return text, False
    stripped = text.lstrip()
    if not stripped.lower().startswith(prefix.lower()):
        return text, False
    offset = len(text) - len(stripped)
    return (text[:offset] + stripped[len(prefix):]).lstrip(), True


def _splice_suffix(text: str, suffix: str) -> tuple[str, bool]:
    """Mirror of `_splice_prefix` for the tail end."""
    if not suffix:
        return text, False
    stripped = text.rstrip()
    if not stripped.lower().endswith(suffix.lower()):
        return text, False
    return stripped[:-len(suffix)].rstrip(), True


def _trimmed_text(transcript: str, start: float, end: float) -> str:
    """Text of the lines that lie more than half inside the trimmed-off [start, end] seconds.

    A line that only touches or slightly overlaps the range belongs to the text that stays.
    """
    return ' '.join(
        span['text'] for span in extract_timed_spans_in_range(transcript, start, end)
        if min(span['end'], end) - max(span['start'], start) > (span['end'] - span['start']) / 2
    )


def _replace_trimmed_variants(variants: list, trimmed: str, splice, derived: list[str]) -> list:
    """Swap the variants that hold trimmed-off text for the ones derived from the text that stays.

    A variant is replaced when it lies inside `trimmed`, or when `splice` finds `trimmed` at its
    outer edge. Others were sampled from other reads and are kept.
    """
    trimmed_folded = collapse_whitespace(trimmed).lower()
    kept = [v for v in variants
            if collapse_whitespace(v).lower() not in trimmed_folded and not splice(v, trimmed)[1]]
    if len(kept) == len(variants):
        return variants
    return kept + [phrase for phrase in derived if phrase not in kept]


def _side_count(data, field):
    values = data.get(field)
    return len(values) if isinstance(values, list) else 0


class PatternService:
    """Manages the pattern hierarchy and promotion.

    Lookup priority: podcast, then network (shared within a network), then
    ad platform (shared by feeds on one DAI platform), then global (all podcasts, typically DAI ads).
    """

    def __init__(self, db=None):
        self.db = db
        self._snapshot = None

    @contextlib.contextmanager
    def pattern_snapshot(self):
        """Share loads of the promotion-check pattern lists across the calls inside the block."""
        self._snapshot = {}
        try:
            yield
        finally:
            self._snapshot = None

    def _promotion_patterns(self, **filters) -> list[dict]:
        """get_ad_patterns(**filters), reused inside pattern_snapshot until a pattern write bumps the db generation."""
        if self._snapshot is None:
            return self.db.get_ad_patterns(**filters)
        generation = self.db._pattern_generation  # one int read, atomic without the writer's lock
        key = tuple(sorted(filters.items()))
        cached = self._snapshot.get(key)
        if cached is None or cached[0] != generation:
            cached = self._snapshot[key] = (generation, self.db.get_ad_patterns(**filters))
        return cached[1]

    def _settled_patterns(self, **filters) -> list[dict]:
        """The promotion read: patterns not waiting for their automatic cleanup review."""
        return self._promotion_patterns(settled=True, **filters)

    def _ad_scope_signatures(self, kind: str) -> list[tuple[str, list[str]]]:
        """Active (id, signatures) rows of the network or platform table, in match order."""
        return self.db.get_ad_scope_signatures(kind) if self.db else []

    def detect_dai_platform(self, feed_url: str, feed_content: str = None) -> str | None:
        """The platform id named anywhere in the feed URL or XML text, else None: a hint, never used for scope or sharing."""
        platforms = self._ad_scope_signatures('platforms')
        if not platforms:
            return None
        feed_url_lower = feed_url.lower()

        # Check URL against known platform domains
        for platform, signatures in platforms:
            for sig in signatures:
                if sig in feed_url_lower:
                    logger.debug(f"Detected DAI platform '{platform}' from URL")
                    return platform

        # Check feed content for platform indicators
        if feed_content:
            content_lower = feed_content.lower()
            for platform, signatures in platforms:
                for sig in signatures:
                    if sig in content_lower:
                        logger.debug(f"Detected DAI platform '{platform}' from feed content")
                        return platform

        return None

    def detect_platform_from_urls(self, feed_url: str, feed_content: str = None) -> str | None:
        """The platform id named by the host of the feed URL or an enclosure URL, else None; text never counts."""
        return platform_for_urls([feed_url], self._ad_scope_signatures('platforms'), enclosure_urls(feed_content))

    def detect_network(self, feed_url: str, feed_title: str = None,
                       feed_description: str = None, feed_author: str = None) -> str | None:
        """Detect the podcast network id from feed metadata, else None."""
        # Combine all metadata for searching
        searchable = ' '.join(filter(None, [
            feed_url.lower(),
            (feed_title or '').lower(),
            (feed_description or '').lower()[:500],
            (feed_author or '').lower()
        ]))

        for network, signatures in self._ad_scope_signatures('networks'):
            for sig in signatures:
                if sig in searchable:
                    logger.debug(f"Detected network '{network}' from feed metadata")
                    return network

        return None

    def get_patterns_for_podcast(
        self,
        podcast_id: str,
        network_id: str = None,
        dai_platform: str = None
    ) -> list[dict]:
        """Applicable patterns for a podcast: podcast scope first, then network, platform, global."""
        if not self.db:
            return []

        patterns = []

        # Priority 1: Podcast-specific patterns
        podcast_patterns = self.db.get_ad_patterns(
            scope='podcast',
            podcast_id=podcast_id,
            active_only=True,
            for_matching=True
        )
        for p in podcast_patterns:
            p['_priority'] = 0
        patterns.extend(podcast_patterns)

        # Priority 2: Network patterns (if network_id provided)
        if network_id:
            network_patterns = self.db.get_ad_patterns(
                scope='network',
                network_id=network_id,
                active_only=True,
                for_matching=True
            )
            for p in network_patterns:
                p['_priority'] = 1
            patterns.extend(network_patterns)

        # Priority 3: Ad platform patterns; the scope rule (no platform, no match) is pattern_passes_scope's
        if dai_platform:
            platform_patterns = [
                p for p in self.db.get_ad_patterns(scope='platform', active_only=True, for_matching=True)
                if pattern_passes_scope('platform', None, None, podcast_id=podcast_id,
                                        network_id=network_id,
                                        pattern_platform=p.get('dai_platform'), platform=dai_platform)
            ]
            for p in platform_patterns:
                p['_priority'] = 2
            patterns.extend(platform_patterns)

        # Priority 4: Global patterns
        global_patterns = self.db.get_ad_patterns(
            scope='global',
            active_only=True,
            for_matching=True
        )
        for p in global_patterns:
            p['_priority'] = 3
        patterns.extend(global_patterns)

        # Sort by priority, then by confirmation count
        patterns.sort(key=lambda p: (p['_priority'], -p.get('confirmation_count', 0)))

        return patterns

    def check_for_promotion(self, pattern_id: int) -> str | None:
        """New scope if the pattern qualifies for promotion, else None."""
        if not self.db:
            return None

        pattern = self.db.get_ad_pattern_by_id(pattern_id)
        if not pattern or not pattern.get('is_active') or is_queued(pattern):
            return None

        current_scope = pattern.get('scope')

        # A community row keeps the scope its tier placed it at.
        if pattern.get('source') == 'community':
            return None

        if current_scope == 'podcast':
            # Check if pattern matches across multiple podcasts in same network
            similar_count = self._count_similar_patterns_in_network(pattern)
            if similar_count >= PODCAST_TO_NETWORK_THRESHOLD:
                logger.info(
                    f"Pattern {pattern_id} qualifies for network promotion "
                    f"({similar_count} similar patterns in network)"
                )
                return 'network'

        elif current_scope == 'network':
            # Check if pattern matches across multiple networks
            network_count = self._count_networks_with_similar_pattern(pattern)
            if network_count >= NETWORK_TO_GLOBAL_THRESHOLD:
                logger.info(
                    f"Pattern {pattern_id} qualifies for global promotion "
                    f"({network_count} networks with similar patterns)"
                )
                return 'global'

        return None

    def promote_pattern(self, pattern_id: int, new_scope: str) -> bool:
        """Promote a pattern to new_scope ('network' or 'global'); True on success."""
        if not self.db:
            return False

        try:
            pattern = self.db.get_ad_pattern_by_id(pattern_id)
            if not pattern or pattern.get('source') == 'community':
                return False

            # A network pattern matches only feeds on its network_id.
            network_id = None
            if new_scope == 'network':
                network_id = network_for_network_scope(self.db, pattern)
                if network_id is None:
                    logger.warning(f"Pattern {pattern_id} has no network to promote into")
                    return False

            # Update pattern scope
            self.db.update_ad_pattern(
                pattern_id, scope=new_scope, **({'network_id': network_id} if network_id else {}))

            # Log the promotion
            self.db.create_pattern_correction(
                pattern_id=pattern_id,
                correction_type='promotion',
                text_snippet=f"Auto-promoted from {pattern['scope']} to {new_scope}"
            )

            logger.info(f"Promoted pattern {pattern_id} to {new_scope} scope")

            # Consolidate similar patterns at the new scope level
            scope_patterns = self._settled_patterns(scope=new_scope, network_id=network_id)
            template = pattern.get('text_template', '')
            similar_ids = [pattern_id]
            for p in scope_patterns:
                if merge_refusal(pattern, p):
                    continue
                if p['id'] != pattern_id and self._patterns_similar(template, p.get('text_template', '')):
                    similar_ids.append(p['id'])
            if len(similar_ids) > 1:
                merged_id = self.merge_similar_patterns(similar_ids, new_scope, network_id)
                if merged_id:
                    logger.info(
                        f"Merged promoted pattern {pattern_id} with "
                        f"{len(similar_ids) - 1} similar {new_scope} patterns into {merged_id}"
                    )

            return True

        except Exception as e:
            logger.error(f"Failed to promote pattern {pattern_id}: {e}")
            return False

    def merge_similar_patterns(
        self,
        pattern_ids: list[int],
        target_scope: str = 'network',
        network_id: str | None = None
    ) -> int | None:
        """Merge similar patterns into one; returns its ID, or None on failure.

        Combines templates and intro/outro variants; the result inherits the
        highest confirmation count.
        """
        if not self.db or len(pattern_ids) < 2:
            return None

        try:
            patterns = [self.db.get_ad_pattern_by_id(pid) for pid in pattern_ids]
            patterns = [p for p in patterns if p is not None]

            if len(patterns) < 2:
                return None

            refusal = merge_refusal(*patterns)
            if refusal:
                logger.warning(f"Refusing to merge patterns {pattern_ids}: {refusal}")
                return None

            # Union intro/outro variants through the shared helper so they are
            # deduped and capped (the old set() union grew unbounded and lost
            # order).
            merged_intros, merged_outros = merge_variants(patterns)
            sponsors = set()
            best_template = None
            best_template_len = 0
            best_confirmation = 0

            for pattern in patterns:
                # Collect sponsors
                if pattern.get('sponsor'):
                    sponsors.add(pattern['sponsor'])

                # Use highest confirmation_count as canonical (length as tiebreaker)
                conf = pattern.get('confirmation_count', 0)
                template = pattern.get('text_template', '')
                template_len = len(template) if template else 0

                if (conf > best_confirmation or
                        (conf == best_confirmation and template_len > best_template_len)):
                    best_template = template
                    best_template_len = template_len
                    best_confirmation = conf

            # Create merged pattern
            merged_sponsor_name = list(sponsors)[0] if len(sponsors) == 1 else None
            merged_sponsor_id = (
                get_or_create_known_sponsor(self.db, merged_sponsor_name)
                if merged_sponsor_name else None
            )
            # Inherit language from source patterns when they agree; otherwise
            # leave null (language-agnostic) rather than stamping the current
            # whisper setting onto a merger across languages.
            source_langs = {p.get('source_language') for p in patterns if p.get('source_language')}
            merged_language = next(iter(source_langs)) if len(source_langs) == 1 else None

            # Reject merges whose template names sponsors outside the consolidated
            # one: a kitchen-sink template over-matches any episode mentioning 2-3 of them.
            known_sponsors = self.db.get_known_sponsors(active_only=True)
            sponsor_row = None
            if merged_sponsor_name:
                merged_lower = merged_sponsor_name.lower()
                sponsor_row = next(
                    (s for s in known_sponsors
                     if (s.get('name') or '').lower() == merged_lower),
                    None,
                )
            declared_lower = declared_sponsor_names_lower(sponsor_row)
            if merged_sponsor_name:
                declared_lower.add(merged_sponsor_name.lower())
            foreign = find_foreign_sponsors(
                best_template or '',
                declared_lower,
                known_sponsors,
                require_active=True,
            )
            if foreign:
                logger.warning(
                    "Aborting merge of patterns %s: combined template names "
                    "foreign sponsors %s",
                    pattern_ids,
                    foreign[:5],
                )
                return None

            categories = {p.get('category') for p in patterns}
            if len(categories) > 1:
                logger.debug(
                    f"Skipping merge of patterns {pattern_ids}: mixed categories {categories}")
                return None

            merged_id = self.db.create_ad_pattern(
                scope=target_scope,
                category=categories.pop(),
                text_template=best_template,
                sponsor_id=merged_sponsor_id,
                network_id=network_id,
                intro_variants=merged_intros,
                outro_variants=merged_outros,
                source_language=merged_language,
                source=merged_source(*patterns),
            )

            # Update confirmation count
            self.db.update_ad_pattern(merged_id, confirmation_count=best_confirmation)

            # Disable original patterns
            for pid in pattern_ids:
                self.db.update_ad_pattern(
                    pid,
                    is_active=False,
                    disabled_reason=f"Merged into pattern {merged_id}"
                )

            logger.info(
                f"Merged {len(pattern_ids)} patterns into new {target_scope} "
                f"pattern {merged_id}"
            )
            return merged_id

        except Exception as e:
            logger.error(f"Failed to merge patterns: {e}")
            return None

    def _count_similar_patterns_in_network(self, pattern: dict) -> int:
        """Count how many podcasts in the same network have similar patterns."""
        if not self.db:
            return 0

        network_id = pattern.get('network_id')
        if not network_id:
            return 0

        # Get all podcast-scoped patterns in the network
        all_patterns = self._settled_patterns(scope='podcast', network_id=network_id)

        # Count unique podcasts with similar patterns
        similar_podcasts = set()
        template = pattern.get('text_template', '')

        for p in all_patterns:
            if p['id'] == pattern['id']:
                continue
            if self._patterns_similar(template, p.get('text_template', '')):
                podcast_id = p.get('podcast_id')
                if podcast_id:
                    similar_podcasts.add(podcast_id)

        return len(similar_podcasts)

    def _count_networks_with_similar_pattern(self, pattern: dict) -> int:
        """Count how many networks have similar patterns."""
        if not self.db:
            return 0

        # Get all network-scoped patterns
        all_patterns = self._promotion_patterns(scope='network')

        # Count unique networks with similar patterns
        similar_networks = set()
        template = pattern.get('text_template', '')

        for p in all_patterns:
            if p['id'] == pattern['id']:
                continue
            if self._patterns_similar(template, p.get('text_template', '')):
                network_id = p.get('network_id')
                if network_id:
                    similar_networks.add(network_id)

        return len(similar_networks)

    def _patterns_similar(self, text1: str, text2: str) -> bool:
        """Check if two pattern texts are similar enough to merge."""
        if not text1 or not text2:
            return False

        try:
            from rapidfuzz import fuzz
            similarity = fuzz.ratio(text1.lower(), text2.lower()) / 100
            return similarity >= PROMOTION_SIMILARITY_THRESHOLD
        except ImportError:
            # Fallback to simple comparison
            return text1.lower()[:100] == text2.lower()[:100]

    def record_pattern_match(
        self,
        pattern_id: int,
        episode_id: str = None,
        observed_duration: float = None,
        promote: bool = True,
    ) -> None:
        """Record a match (updates last_matched_at); checks promotion unless promote is False.

        observed_duration is in seconds.
        """
        if not self.db:
            return

        try:
            # Atomic increment
            self.db.increment_pattern_match(pattern_id)

            # Update duration running average if provided
            if observed_duration is not None and observed_duration > 0:
                self.db.update_pattern_duration(pattern_id, observed_duration)

            if not promote:
                return

            # Check if this sponsor qualifies for global promotion
            pattern = self.db.get_ad_pattern_by_id(pattern_id)
            if pattern:
                sponsor = pattern.get('sponsor')
                if sponsor and self.check_sponsor_global_promotion(sponsor):
                    self.auto_promote_sponsor_patterns(sponsor)

            # Check for promotion
            new_scope = self.check_for_promotion(pattern_id)
            if new_scope:
                self.promote_pattern(pattern_id, new_scope)

        except Exception as e:
            logger.error(f"Failed to record pattern match: {e}")

    def update_duration(self, pattern_id: int, observed_duration: float):
        """Update pattern avg_duration from an observed match duration."""
        if not self.db:
            return
        if observed_duration is not None and observed_duration > 0:
            self.db.update_pattern_duration(pattern_id, observed_duration)

    def update_podcast_metadata(
        self,
        podcast_id: str,
        feed_url: str,
        feed_content: str = None,
        feed_title: str = None,
        feed_description: str = None,
        feed_author: str = None
    ) -> dict[str, str | None]:
        """Detect and store DAI platform and network; returns {'dai_platform', 'dai_platform_hint', 'network_id'}.

        `dai_platform` is the platform named by a feed or enclosure URL host, the only one
        matching and sharing use; a platform found only in feed text is `dai_platform_hint`.
        """
        result = {
            'dai_platform': None,
            'dai_platform_hint': None,
            'network_id': None
        }

        # Detect DAI platform
        dai_platform = self.detect_platform_from_urls(feed_url, feed_content)
        platform_hint = None if dai_platform else self.detect_dai_platform(feed_url, feed_content)
        result['dai_platform'] = dai_platform
        result['dai_platform_hint'] = platform_hint

        # Detect network
        network_id = self.detect_network(
            feed_url, feed_title, feed_description, feed_author
        )
        if network_id:
            result['network_id'] = network_id

        # Update podcast in database
        if self.db and (dai_platform or platform_hint or network_id):
            try:
                stored = self.db.get_podcast_row(podcast_id) or {}
                old = (stored.get('dai_platform') or None, stored.get('network_id') or None)
                new = (dai_platform or None, network_id or None)
                hint_unchanged = (stored.get('dai_platform_hint') or None) == (platform_hint or None)
                if stored and old == new and hint_unchanged:
                    # Templates created or promoted with a different network can drift; re-sync only then.
                    effective = stored.get('network_id_override') or stored.get('network_id') or None
                    if self.db.network_cue_templates_stale(stored['id'], effective):
                        with self.db.transaction(immediate=True) as conn:
                            self.db.retag_network_cue_templates(stored['id'], effective, conn=conn)
                    return result
                # Same transaction: a failed retag must not leave the
                # podcast on the new network with stranded templates.
                with self.db.transaction(immediate=True) as conn:
                    self.db.update_podcast(
                        podcast_id, conn=conn,
                        dai_platform=dai_platform,
                        dai_platform_hint=platform_hint,
                        network_id=network_id
                    )
                    row = self.db.get_podcast_row(podcast_id)
                    if row:
                        effective_network = row.get('network_id_override') or row.get('network_id') or None
                        self.db.retag_network_cue_templates(
                            row['id'], effective_network, conn=conn)
                logger.info(
                    f"Updated podcast {podcast_id}: platform {old[0]} -> {new[0]}, "
                    f"network {old[1]} -> {new[1]}"
                )
            except Exception as e:
                logger.error(f"Failed to update podcast metadata: {e}")

        return result

    def _promotable_sponsor_patterns(self, sponsor: str, patterns: list[dict] | None = None) -> list[dict]:
        """Podcast-scoped patterns of sponsor whose own text names it, by name or alias."""
        row = get_sponsor_row_or_stub(self.db, sponsor)
        sponsor_lower = sponsor.lower()
        return [
            pattern for pattern in (self._settled_patterns(scope='podcast') if patterns is None else patterns)
            if (pattern.get('sponsor') or '').lower() == sponsor_lower
            and count_brand_occurrences(pattern.get('text_template') or '', row) >= 1]

    def check_sponsor_global_promotion(self, sponsor: str) -> bool:
        """True if the sponsor appears in 3+ podcasts, warranting global promotion."""
        if not self.db or not sponsor:
            return False

        try:
            podcasts_with_sponsor = {
                pattern['podcast_id']
                for pattern in self._promotable_sponsor_patterns(sponsor)
                if pattern.get('podcast_id')}

            count = len(podcasts_with_sponsor)
            if count >= SPONSOR_GLOBAL_THRESHOLD:
                logger.info(
                    f"Sponsor '{sponsor}' found in {count} podcasts, "
                    f"qualifies for global promotion"
                )
                return True

            return False

        except Exception as e:
            logger.error(f"Error checking sponsor global promotion: {e}")
            return False

    def auto_promote_sponsor_patterns(self, sponsor: str) -> int:
        """Promote all of a sponsor's patterns to global scope; returns the count promoted."""
        if not self.db or not sponsor:
            return 0

        try:
            # Include disabled globals so an operator-disabled pattern is not recreated
            global_patterns = self._promotion_patterns(scope='global', active_only=False)
            sponsor_lower = sponsor.lower()

            for pattern in global_patterns:
                pattern_sponsor = pattern.get('sponsor', '')
                if pattern_sponsor and pattern_sponsor.lower() == sponsor_lower:
                    logger.debug(f"Sponsor '{sponsor}' already has global patterns")
                    return 0

            # Read straight from the db: counter-only writes do not bump the generation but change confirmation_count.
            patterns_to_promote = self._promotable_sponsor_patterns(
                sponsor, self._settled_patterns(scope='podcast'))

            if not patterns_to_promote:
                return 0

            categories = {p.get('category') for p in patterns_to_promote}
            if len(categories) > 1:
                logger.debug(
                    f"Skipping promotion of sponsor '{sponsor}': mixed categories {categories}")
                return 0

            # Find the pattern with highest confirmation count to use as template
            best_pattern = max(
                patterns_to_promote,
                key=lambda p: p.get('confirmation_count', 0)
            )

            # Template, phrases and duration come from one source read; a duration beyond what the
            # template can hold is dropped, and a kept one is stored as one sample (duration_samples = 1).
            intro_variants, outro_variants = variants_for_pattern(best_pattern)
            template = best_pattern.get('text_template') or ''
            source_duration = best_pattern.get('avg_duration')
            duration = (source_duration if source_duration
                        and 0 < source_duration <= max_read_length(None, template) else None)

            # Create new global pattern
            sponsor_id = get_or_create_known_sponsor(self.db, sponsor)
            global_id = self.db.create_ad_pattern(
                scope='global',
                category=categories.pop(),
                text_template=best_pattern.get('text_template'),
                sponsor_id=sponsor_id,
                intro_variants=intro_variants,
                outro_variants=outro_variants,
                duration=duration,
                source_language=best_pattern.get('source_language'),
            )

            if global_id:
                # Sum all confirmation counts
                total_confirmations = sum(
                    p.get('confirmation_count', 0) for p in patterns_to_promote
                )
                self.db.update_ad_pattern(
                    global_id,
                    confirmation_count=total_confirmations
                )

                logger.info(
                    f"Created global pattern {global_id} for sponsor '{sponsor}' "
                    f"(from {len(patterns_to_promote)} podcast patterns)"
                )

                # Log the promotion
                self.db.create_pattern_correction(
                    pattern_id=global_id,
                    correction_type='auto_promotion',
                    text_snippet=f"Auto-created global pattern for sponsor '{sponsor}' "
                                 f"appearing in {len(patterns_to_promote)} podcasts"
                )

                return 1

            return 0

        except Exception as e:
            logger.error(f"Error promoting sponsor patterns: {e}")
            return 0

    def record_verification_misses(self, slug: str, episode_id: str,
                                   missed_ads: list[dict],
                                   segments: list[dict] | None = None) -> None:
        """Record ads found by verification that were missed by the first pass.

        Boosts matching patterns; when ``segments`` is given, also auto-creates
        a podcast-scoped pattern for any unmatched sponsor so the cheap
        text_pattern stage catches it next time. missed_ads items carry
        sponsor, start, end, confidence.
        """
        if not self.db:
            return

        # Load patterns once for all missed ads (avoid N+1 queries)
        patterns = self.get_patterns_for_podcast(slug, dai_platform=self.db.get_effective_dai_platform(slug))
        matcher = self.text_pattern_matcher() if segments else None
        queue_cleanup = None

        # Read at call time (not cached) so settings changes apply on the
        # next run without a restart.
        min_confidence_short = self.db.get_setting_float(
            'learning_min_confidence', LEARNING_MIN_CONFIDENCE
        )
        min_confidence_long = self.db.get_setting_float(
            'learning_min_confidence_long', LEARNING_MIN_CONFIDENCE_LONG
        )

        for ad in missed_ads:
            sponsor = ad.get('sponsor')
            if not sponsor or sponsor.lower() in ('unknown', 'n/a', ''):
                continue

            # Filter parity with ad_detector.learn_from_detections: require
            # confidence and a sane sponsor, not every verification miss.
            confidence = float(ad.get('confidence') or 0.0)
            duration = float(ad.get('end') or 0.0) - float(ad.get('start') or 0.0)
            min_confidence = (
                min_confidence_long
                if duration > LEARNING_LONG_DURATION_THRESHOLD
                else min_confidence_short
            )
            if confidence < min_confidence:
                logger.info(
                    f"[{slug}:{episode_id}] Rejecting verification miss for "
                    f"'{sponsor}' (confidence {confidence:.2f} < {min_confidence:.2f})"
                )
                continue

            reason_text = (ad.get('reason') or '').strip()
            if is_sponsor_reasoning_rationale(reason_text):
                logger.info(
                    f"[{slug}:{episode_id}] Rejecting verification miss for "
                    f"'{sponsor}' (reason looks like an LLM rationale, not an "
                    f"ad: {reason_text[:80]!r})"
                )
                continue

            clean_sponsor = sanitize_sponsor_label(sponsor, show_name=slug)
            if clean_sponsor is None:
                logger.info(
                    f"[{slug}:{episode_id}] Rejecting verification miss for "
                    f"'{sponsor}' (segment or structure name, not an advertiser)"
                )
                continue

            # The normalized label is what is learned and what the registry row
            # is named; the raw slot may still carry a credit lead-in.
            sponsor = canonical_sponsor(clean_sponsor)

            try:
                matched = False
                for pattern in patterns:
                    if (pattern.get('sponsor') or '').lower() == sponsor.lower():
                        # Boost the pattern's confirmation count
                        self.record_pattern_match(
                            pattern['id'],
                            episode_id=episode_id,
                            observed_duration=ad.get('end', 0) - ad.get('start', 0)
                        )
                        logger.info(
                            f"[{slug}:{episode_id}] Boosted pattern {pattern['id']} "
                            f"for missed sponsor '{sponsor}'"
                        )
                        matched = True
                        break

                if matched:
                    continue

                if matcher is None:
                    logger.info(
                        f"[{slug}:{episode_id}] No existing pattern for missed sponsor "
                        f"'{sponsor}' and no transcript segments available for auto-creation"
                    )
                    continue

                # Occurrence gate: a real sponsor read names the brand at least
                # twice (intro + outro); skipped for categories like self-promo.
                start_s = float(ad.get('start') or 0.0)
                end_s = float(ad.get('end') or 0.0)
                category = ad.get('category')
                if category is None or category == 'sponsor':
                    window_text = extract_text_from_segments(segments, start_s, end_s)
                    sponsor_row = get_sponsor_row_or_stub(self.db, sponsor)
                    occurrences = count_brand_occurrences(window_text, sponsor_row)
                    if occurrences < 2:
                        logger.info(
                            f"[{slug}:{episode_id}] Rejecting verification miss for "
                            f"'{sponsor}' (brand appears only {occurrences}x in "
                            f"{start_s:.0f}-{end_s:.0f}s window - likely a host "
                            f"name-drop, not a sponsor read)"
                        )
                        continue

                if queue_cleanup is None:
                    queue_cleanup = auto_review_can_run(self.db)
                pattern_ids = matcher.create_patterns_from_ad(
                    segments=segments,
                    start=ad.get('start', 0),
                    end=ad.get('end', 0),
                    sponsor=sponsor,
                    scope='podcast',
                    podcast_id=slug,
                    episode_id=episode_id,
                    category=ad.get('category'),
                    ad=ad,
                    queue_cleanup=queue_cleanup,
                )
                if pattern_ids:
                    logger.info(
                        f"[{slug}:{episode_id}] Auto-created {len(pattern_ids)} "
                        f"pattern(s) for sponsor '{sponsor}' from verification miss"
                    )
                else:
                    logger.info(
                        f"[{slug}:{episode_id}] Declined to auto-create pattern "
                        f"for '{sponsor}' (validator rejected)"
                    )
            except Exception as e:
                logger.warning(
                    f"[{slug}:{episode_id}] Failed to process verification miss "
                    f"for '{sponsor}': {e}"
                )

    def text_pattern_matcher(self) -> TextPatternMatcher:
        """The matcher this service shares, built once on first use. Callers
        outside the pipeline use it rather than building a per-request one,
        which would reload the whole sponsor registry."""
        if getattr(self, '_text_pattern_matcher', None) is None:
            self._text_pattern_matcher = TextPatternMatcher(db=self.db)
        return self._text_pattern_matcher

    def rewrite_pattern_from_bounds(
        self,
        pattern_id: int,
        transcript: str,
        original_start: float,
        original_end: float,
        new_start: float,
        new_end: float,
    ) -> bool:
        """Trim a pattern's text_template by the slice that fell outside the new bounds.

        Splices the head slice [original_start, new_start) and tail slice
        (new_end, original_end] out of `text_template` if they appear at its
        start/end. Deliberately not a full re-extract from the new bounds,
        which would fit the template to one episode's transcription and risk
        breaking matches on episodes with the cleaner version.

        An intro or outro variant from a removed slice is replaced with one
        derived from the trimmed template. Community patterns are never
        rewritten. Returns True when the pattern changed.
        """
        if not self.db or not transcript:
            return False

        pattern = self.db.get_ad_pattern_by_id(pattern_id)
        if not pattern:
            logger.warning(f"rewrite_pattern_from_bounds: pattern {pattern_id} not found")
            return False
        if not is_own(pattern):
            logger.info(
                f"rewrite_pattern_from_bounds: skipping AdSieve pattern "
                f"{pattern_id} (source={pattern.get('source')})"
            )
            return False

        old_text = pattern.get('text_template') or ''
        if not old_text:
            return False

        head_trim = _trimmed_text(transcript, original_start, new_start)
        tail_trim = _trimmed_text(transcript, new_end, original_end)

        new_template, head_applied = _splice_prefix(old_text, head_trim)
        new_template, tail_applied = _splice_suffix(new_template, tail_trim)

        if not (head_applied or tail_applied):
            logger.info(
                f"rewrite_pattern_from_bounds: pattern {pattern_id} trim slices "
                f"do not match the existing template (head={len(head_trim)} "
                f"chars, tail={len(tail_trim)} chars); skipping rewrite"
            )
            return False

        if len(new_template) < 50:
            logger.info(
                f"rewrite_pattern_from_bounds: pattern {pattern_id} trimmed "
                f"template too short ({len(new_template)} chars); skipping rewrite"
            )
            return False

        try:
            intro_variants = json.loads(pattern.get('intro_variants') or '[]') or []
        except (TypeError, ValueError):
            intro_variants = []
        try:
            outro_variants = json.loads(pattern.get('outro_variants') or '[]') or []
        except (TypeError, ValueError):
            outro_variants = []

        derived_intro, derived_outro = derive_intro_outro(new_template)
        if head_applied:
            intro_variants = _replace_trimmed_variants(intro_variants, head_trim, _splice_prefix, derived_intro)
        if tail_applied:
            outro_variants = _replace_trimmed_variants(outro_variants, tail_trim, _splice_suffix, derived_outro)

        self.db.update_ad_pattern(
            pattern_id,
            text_template=new_template,
            intro_variants=intro_variants,
            outro_variants=outro_variants,
        )
        logger.info(
            f"rewrite_pattern_from_bounds: pattern {pattern_id} trimmed "
            f"(head={len(head_trim) if head_applied else 0} chars, "
            f"tail={len(tail_trim) if tail_applied else 0} chars); "
            f"template now {len(new_template)} chars"
        )
        # Invalidate the cached matcher so it reloads on next match call.
        self._text_pattern_matcher = None
        return True

    def import_community_pattern(self, data: dict, *, recheck: bool = False,
                                 lookups: ScopeLookups | None = None) -> int:
        """Insert or update an ad pattern carrying a community_id.

        New community_id inserts with source='community'; an existing one with a
        higher `version` (or a different content_hash) updates in place unless `protected_from_sync = 1`.
        The tier's network_id, ad_platform_id or show_guid picks its scope; legacy tier_id is also accepted.
        `recheck` skips the unchanged-content gate so a row a sync turned off can be placed again;
        `lookups` lets a batch share one read of the network, platform and show lists.
        Returns the pattern id; raises PatternRejected (a ValueError) on missing required fields and
        PatternSkipped when this instance has no network, platform or show for the tier.
        """
        if not self.db:
            raise ValueError("import_community_pattern requires a database")

        required = ('community_id', 'text_template')
        missing = [k for k in required if not data.get(k)]
        if missing:
            raise PatternRejected(f"import_community_pattern: missing fields {missing}")

        sides = {f: _side_count(data, f) for f in ('intro_variants', 'outro_variants')}
        data = cap_received_variants(data)
        rejections = validate_pattern(data)
        if rejections:
            raise PatternRejected(f"import_community_pattern: rejected: {'; '.join(rejections)}")

        community_id = data['community_id']
        kept = {f: _side_count(data, f) for f in sides}
        if kept != sides:
            logger.info(f"import_community_pattern: community_id={community_id} variants capped {sides} -> {kept}")
        version = int(data.get('version') or 1)
        content_hash = data.get('content_hash')

        existing = self.db.find_pattern_by_community_id(community_id)
        if existing:
            if existing.get('protected_from_sync'):
                logger.info(
                    f"import_community_pattern: community_id={community_id} "
                    f"is protected; skipping"
                )
                return existing['id']
            # Update gate: with a content_hash (thin-index sync) update when it differs;
            # without one (manual import) fall back to version-greater-than.
            if not recheck:
                if content_hash is not None:
                    if content_hash == existing.get('content_hash'):
                        return existing['id']
                elif version <= int(existing.get('version') or 1):
                    return existing['id']

        # Before the sponsor row is created, so a pattern this instance cannot place leaves nothing behind.
        try:
            target = resolve_import_scope(self.db, data, lookups)
        except PatternSkipped as skipped:
            # An update that cannot be placed must not leave the older, wider row matching.
            if existing:
                skipped.deactivated = disable_for_sync(self.db, existing, DISABLED_TIER_UNPLACEABLE)
            raise

        sponsor_name = data.get('sponsor')
        sponsor_id = get_or_create_known_sponsor(self.db, sponsor_name, origin='sync') if sponsor_name else None
        if sponsor_name and sponsor_id is None:
            raise PatternRejected("import_community_pattern: rejected: sponsor name is not usable")

        if existing:
            update_kwargs = dict(
                text_template=data['text_template'],
                intro_variants=data.get('intro_variants') or [],
                outro_variants=data.get('outro_variants') or [],
                sponsor_id=sponsor_id,
                version=version,
                submitted_app_version=data.get('submitted_app_version'),
                source_language=data.get('source_language'),
                content_hash=content_hash,
            )
            update_kwargs.update(reenable_fields(existing, DISABLED_TIER_UNPLACEABLE))
            # A payload without a tier keeps the stored scope, which the operator may have changed.
            if data.get('tier') is not None:
                update_kwargs.update(scope=target.scope, podcast_id=target.podcast_id,
                                     network_id=target.network_id, dai_platform=target.dai_platform)
            # Overwrite category/last_confirmed_at only when the payload carries the
            # key: an old-format payload lacking it must not null out a stored value.
            if 'category' in data:
                update_kwargs['category'] = data.get('category')
            if 'last_confirmed_at' in data:
                update_kwargs['community_last_confirmed_at'] = data.get('last_confirmed_at')
            self.db.update_community_pattern(existing['id'], **update_kwargs)
            return existing['id']

        # A podcast_id or network_id carried by an older bundle is never read: only the tier places the row.
        pattern_id = self.db.create_ad_pattern(
            scope=target.scope,
            text_template=data['text_template'],
            sponsor_id=sponsor_id,
            podcast_id=target.podcast_id,
            network_id=target.network_id,
            dai_platform=target.dai_platform,
            intro_variants=data.get('intro_variants') or [],
            outro_variants=data.get('outro_variants') or [],
            created_by='community',
            source='community',
            community_id=community_id,
            version=version,
            submitted_app_version=data.get('submitted_app_version'),
            protected_from_sync=0,
            source_language=data.get('source_language'),
            content_hash=content_hash,
            duration=data.get('avg_duration'),
            category=data.get('category'),
            community_last_confirmed_at=data.get('last_confirmed_at'),
        )
        return pattern_id
