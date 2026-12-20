import ExternalLink from './ExternalLink';
import { CULVERT_ACCEPTABLE_USE_URL, CULVERT_PRIVACY_URL } from '../utils/culvertLinks';

interface Props {
  // Authenticated feeds are off and turning Culvert on switches them on.
  feedAuthWillTurnOn?: boolean;
  // Name the OPML export as the way to re-add feeds whose local URL gains a key.
  mentionOpml?: boolean;
  // The configured relay server is the default one; any other relay is run by someone else.
  officialRelay: boolean;
  // Review links in episode notes are on; relayed feeds carry them with the local address and show names.
  reviewLinksOn?: boolean;
}

const PASS_THROUGH = 'Your feeds and audio pass through the relay to reach your podcast app.';

// What a person agrees to before Culvert is turned on; shared by the Settings prompt and first-run setup.
function CulvertDisclosure({ feedAuthWillTurnOn = false, mentionOpml = true, officialRelay, reviewLinksOn = false }: Props) {
  return (
    <div className="space-y-3">
      <ul className="list-disc space-y-1.5 pl-5">
        <li>Your feed address becomes public through the Culvert relay.</li>
        <li>
          {PASS_THROUGH}{' '}
          {officialRelay
            ? 'The official relay keeps no copy and no record of what you listen to.'
            : 'This relay is run by someone else, and its operator decides what it keeps.'}
        </li>
        <li>This server must stay on. While it is off, remote feeds do not load.</li>
        {feedAuthWillTurnOn && (
          <li>
            Authenticated feeds will be turned on. Local feed URLs gain a key and change once.
            {mentionOpml && ' Export an OPML file from Data management afterwards to re-add them in your apps.'}
          </li>
        )}
        {reviewLinksOn && (
          <li>Review links in episode notes are on, so relayed feeds also show your local address and feed names.</li>
        )}
      </ul>
      <p className="text-muted-foreground">
        Read the{' '}
        <ExternalLink href={CULVERT_ACCEPTABLE_USE_URL}>acceptable use policy</ExternalLink>
        {' '}and the{' '}
        <ExternalLink href={CULVERT_PRIVACY_URL}>privacy statement</ExternalLink>
        {' '}first.
      </p>
    </div>
  );
}

export default CulvertDisclosure;
