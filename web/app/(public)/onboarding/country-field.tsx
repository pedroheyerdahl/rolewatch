'use client';

import { useId, useState, type KeyboardEvent } from 'react';

function searchText(value: string) {
  return value.normalize('NFD').replace(/\p{M}/gu, '').trim().toLowerCase();
}

export function CountryField({
  countries,
  value,
  onChange,
}: {
  countries: [string, string][];
  value: string;
  onChange: (code: string) => void;
}) {
  const id = useId();
  const [query, setQuery] = useState(() => countries.find(([code]) => code === value)?.[1] ?? '');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const search = searchText(query);
  const options = countries
    .map(([code, name]) => {
      const normalized = searchText(name);
      const rank =
        code.toLowerCase() === search || normalized === search
          ? 0
          : normalized.startsWith(search)
            ? 1
            : 2;
      return { code, name, normalized, rank };
    })
    .filter(({ normalized, rank }) => search && (rank < 2 || normalized.includes(search)))
    .sort((a, b) => a.rank - b.rank)
    .slice(0, 6);
  const expanded = open && options.length > 0;
  const listId = `${id}-suggestions`;
  const activeOption = expanded ? options[active] : undefined;

  function close() {
    setOpen(false);
    setActive(-1);
  }

  function select({ code, name }: { code: string; name: string }) {
    setQuery(name);
    onChange(code);
    close();
  }

  function handleKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === 'Escape' && open) {
      event.preventDefault();
      close();
    } else if (event.key === 'Enter' && expanded) {
      event.preventDefault();
      const option = activeOption ?? (options.length === 1 ? options[0] : undefined);
      if (option) select(option);
    } else if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && options.length) {
      event.preventDefault();
      setOpen(true);
      const next =
        event.key === 'ArrowDown' ? active + 1 : active < 0 ? options.length - 1 : active - 1;
      setActive((next + options.length) % options.length);
    }
  }

  return (
    <div className="onboarding-country">
      <label htmlFor={id}>Country of residence</label>
      <input
        id={id}
        role="combobox"
        type="text"
        autoComplete="off"
        spellCheck={false}
        aria-autocomplete="list"
        aria-expanded={expanded}
        aria-controls={expanded ? listId : undefined}
        aria-activedescendant={activeOption ? `${id}-${activeOption.code}` : undefined}
        value={query}
        placeholder="Start typing a country"
        onChange={(event) => {
          setQuery(event.target.value);
          setOpen(true);
          setActive(-1);
          onChange('');
        }}
        onFocus={() => setOpen(!value)}
        onBlur={close}
        onKeyDown={handleKey}
      />
      {expanded && (
        <ul
          id={listId}
          className="onboarding-country-suggestions"
          role="listbox"
          aria-label="Countries"
        >
          {options.map((option, index) => (
            <li
              id={`${id}-${option.code}`}
              key={option.code}
              role="option"
              aria-selected={active === index}
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => select(option)}
            >
              {option.name}
            </li>
          ))}
        </ul>
      )}
      {open && search && !options.length && (
        <p className="onboarding-hint" role="status">
          No countries found.
        </p>
      )}
    </div>
  );
}
