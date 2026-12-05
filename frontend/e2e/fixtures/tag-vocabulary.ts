import { readFileSync } from 'node:fs';
import path from 'node:path';

interface Entry { tag: string; description: string }

// The shipped vocabulary in the shape of GET /tags/vocabulary, so a picker is checked with every real tag.
export function tagVocabulary() {
  const rows = readFileSync(path.resolve(process.cwd(), '../src/seed_data/tag_vocabulary.csv'), 'utf-8').trim().split('\n').slice(1);
  const byCategory: Record<string, Entry[]> = { podcast_genre: [], sponsor_industry: [] };
  for (const row of rows) {
    const [category, tag, ...rest] = row.split(',');
    byCategory[category].push({ tag, description: rest.join(',').replace(/^"|"$/g, '') });
  }
  const special = [{ tag: 'universal', description: 'Sponsor advertises broadly across all podcast genres.' }];
  return {
    vocabulary_version: 1,
    all_tags: [...byCategory.podcast_genre, ...byCategory.sponsor_industry, ...special].map((e) => e.tag).sort(),
    podcast_genres: byCategory.podcast_genre,
    sponsor_industries: byCategory.sponsor_industry,
    special_tags: special,
  };
}
