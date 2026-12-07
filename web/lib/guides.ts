import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parse } from 'yaml';
import { guidesPath } from './public-site';

const contentRoot = join(process.cwd(), 'content', 'guides');
const slugPattern = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

function readEdition(file: string, locale: string) {
  let language: string;
  try {
    [language] = Intl.getCanonicalLocales(locale);
  } catch {
    throw new Error(`${file}: use a locale such as en, pt-BR, or es for the filename`);
  }

  const markdown = readFileSync(file, 'utf8');
  const frontMatter = /^---\r?\n([\s\S]*?)\r?\n---\r?\n/.exec(markdown);
  if (!frontMatter) throw new Error(`${file}: add YAML front matter between --- lines`);

  const fields: unknown = parse(frontMatter[1]);
  function field(name: string) {
    const value = (fields as Record<string, unknown> | null)?.[name];
    if (typeof value !== 'string' || !value.trim()) {
      throw new Error(`${file}: ${name} must be a non-empty string`);
    }
    return value.trim();
  }

  const slug = field('slug');
  if (!slugPattern.test(slug)) throw new Error(`${file}: use a lowercase URL slug with hyphens`);
  const published = field('published');
  const date = new Date(published);
  if (
    !/^\d{4}-\d{2}-\d{2}$/.test(published) ||
    Number.isNaN(date.getTime()) ||
    date.toISOString().slice(0, 10) !== published
  ) {
    throw new Error(`${file}: published must be a valid YYYY-MM-DD date`);
  }

  const body = markdown.slice(frontMatter[0].length).trim();
  if (!body) throw new Error(`${file}: add the guide body below the front matter`);
  const languageName = new Intl.DisplayNames(language, { type: 'language' }).of(language)!;

  return {
    slug,
    path: `${guidesPath}/${slug}`,
    language,
    languageName: languageName[0].toLocaleUpperCase(language) + languageName.slice(1),
    title: field('title'),
    description: field('description'),
    published,
    body,
  };
}

function loadGuideTopics() {
  const slugs = new Set<string>();
  const topics = readdirSync(contentRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => entry.name)
    .sort();

  return topics.flatMap((topic) => {
    const directory = join(contentRoot, topic);
    const languages = new Set<string>();
    const editions = readdirSync(directory, { withFileTypes: true })
      .filter((entry) => entry.isFile() && entry.name.endsWith('.md'))
      .map((entry) => entry.name)
      .sort()
      .map((filename) => {
        const file = join(directory, filename);
        const edition = readEdition(file, filename.slice(0, -3));
        if (slugs.has(edition.slug)) throw new Error(`${file}: duplicate slug ${edition.slug}`);
        if (languages.has(edition.language)) {
          throw new Error(`${file}: duplicate language ${edition.language} for ${topic}`);
        }
        slugs.add(edition.slug);
        languages.add(edition.language);
        return edition;
      });

    if (editions.length === 0) return [];
    const primary = editions.find(({ language }) => language === 'en') ?? editions[0];
    return [{ editions, primary }];
  });
}

let publishedTopics: ReturnType<typeof loadGuideTopics> | undefined;

export function readGuideTopics() {
  if (process.env.NODE_ENV !== 'production') return loadGuideTopics();
  return (publishedTopics ??= loadGuideTopics());
}

export function findGuideEdition(path: string) {
  for (const topic of readGuideTopics()) {
    const guide = topic.editions.find((edition) => edition.path === path);
    if (guide) return { guide, ...topic };
  }
}
