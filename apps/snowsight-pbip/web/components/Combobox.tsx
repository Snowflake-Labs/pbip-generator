// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useId, useMemo, useRef, useState, type KeyboardEvent } from "react";

export interface ComboOption {
  value: string;
  label: string;
  /** Secondary text shown after the label, and searched too. */
  hint?: string;
}

interface Props {
  id: string;
  options: ComboOption[];
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  loading?: boolean;
  /** Shown in place of the list when the options could not be loaded. */
  error?: string | null;
  emptyText?: string;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
  mono?: boolean;
  /** Most options rendered at once; the filter narrows the rest. */
  limit?: number;
}

/** A filterable single-select: type to narrow, arrows to move, Enter to choose, Esc to close. */
export default function Combobox({
  id, options, value, onChange, placeholder, loading, error, emptyText = "No matches", disabled, invalid, describedBy, mono, limit = 200,
}: Props) {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLUListElement>(null);

  const selected = options.find((o) => o.value === value);
  const shown = useMemo(() => {
    const q = (query ?? "").trim().toLowerCase();
    const hits = q ? options.filter((o) => (o.label + " " + (o.hint ?? "") + " " + o.value).toLowerCase().includes(q)) : options;
    return hits.slice(0, limit);
  }, [options, query, limit]);

  const show = (start?: number) => {
    setOpen(true);
    const at = start ?? Math.max(0, shown.findIndex((o) => o.value === value));
    setActive(at);
  };
  const close = () => {
    setOpen(false);
    setQuery(null);
  };
  const choose = (o: ComboOption) => {
    onChange(o.value);
    close();
  };
  const move = (to: number) => {
    const next = Math.max(0, Math.min(shown.length - 1, to));
    setActive(next);
    listRef.current?.children[next]?.scrollIntoView({ block: "nearest" });
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!open) show();
      else move(active + 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) show();
      else move(active - 1);
    } else if (e.key === "Home" && open) {
      e.preventDefault();
      move(0);
    } else if (e.key === "End" && open) {
      e.preventDefault();
      move(shown.length - 1);
    } else if (e.key === "Enter" && open) {
      e.preventDefault();
      const o = shown[active];
      if (o) choose(o);
    } else if (e.key === "Escape" && open) {
      e.preventDefault();
      close();
    }
  };

  const text = query ?? (selected ? selected.label : value);
  const status = loading ? "Loading..." : error ? error : shown.length === 0 ? emptyText : null;

  return (
    <div className={"combobox" + (open ? " open" : "")}>
      <input
        id={id}
        className={mono ? "mono" : undefined}
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && shown[active] ? listId + "-" + active : undefined}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        autoComplete="off"
        spellCheck={false}
        placeholder={loading ? "Loading..." : placeholder}
        disabled={disabled}
        value={text}
        onChange={(e) => { setQuery(e.target.value); show(0); }}
        onFocus={(e) => e.target.select()}
        onClick={() => !open && show()}
        onBlur={close}
        onKeyDown={onKeyDown}
      />
      <span className="combobox-caret" aria-hidden="true">▾</span>
      {open && (
        <ul id={listId} ref={listRef} role="listbox" className="combobox-list">
          {status && <li className="combobox-status" role="presentation">{status}</li>}
          {!loading && !error && shown.map((o, i) => (
            <li
              key={o.value}
              id={listId + "-" + i}
              role="option"
              aria-selected={o.value === value}
              className={i === active ? "active" : undefined}
              onMouseDown={(e) => e.preventDefault()}
              onMouseEnter={() => setActive(i)}
              onClick={() => choose(o)}
            >
              <span className={mono ? "mono" : undefined}>{o.label}</span>
              {o.hint && <span className="combobox-hint">{o.hint}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
