import type { MessageValues } from './locale';
import type { WorkLocation } from './types';

const arrangements = { remote: 'Remote', hybrid: 'Hybrid', onsite: 'On-site' } as const;
type Arrangement = keyof typeof arrangements;
type Word =
  | (typeof arrangements)[Arrangement]
  | 'Remote anywhere'
  | 'Location unclear'
  | 'Posted in {places}'
  | '{count} locations';
type Translate = (english: Word, values?: MessageValues) => string;

/** Where a job is worked, in the reader's language. A summary counts the places once there are more than two. */
export function workLocationLabel(
  { arrangement, places, posted }: WorkLocation,
  t: Translate,
  summary = false,
) {
  if (arrangement === 'remote' && places.join() === 'Anywhere') return t('Remote anywhere');
  const names =
    summary && places.length > 2
      ? t('{count} locations', { count: places.length })
      : places.join(' / ') || t('Location unclear');
  if (!arrangement) return names;
  return `${t(arrangements[arrangement])} · ${posted ? t('Posted in {places}', { places: names }) : names}`;
}

/** The label of a place filter, which the API keys as `arrangement|place`. */
export function placeFilterLabel(value: string, t: Translate) {
  const [arrangement, place] = value.split(/\|([^]*)/);
  return workLocationLabel(
    {
      arrangement: arrangement in arrangements ? (arrangement as Arrangement) : null,
      places: place ? [place] : [],
      posted: false,
    },
    t,
  );
}
