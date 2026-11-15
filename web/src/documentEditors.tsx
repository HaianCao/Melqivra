import type { ChangeEvent } from "react";

import type { DocumentType, JsonObject, JsonValue } from "./types";

let identifierSequence = 0;

function newIdentifier(prefix: string): string {
  identifierSequence += 1;
  const randomUuid = globalThis.crypto?.randomUUID?.();
  const suffix =
    randomUuid?.replaceAll("-", "") ??
    `${Date.now().toString(36)}_${identifierSequence.toString(36)}`;
  return `${prefix}_${suffix}`;
}

function text(payload: JsonObject, key: string, fallback = ""): string {
  const value = payload[key];
  return typeof value === "string" ? value : fallback;
}

function numberValue(payload: JsonObject, key: string, fallback = 0): number {
  const value = payload[key];
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function optionalNumber(payload: JsonObject, key: string): number | null {
  const value = payload[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function strings(payload: JsonObject, key: string): string[] {
  const value = payload[key];
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function objects(payload: JsonObject, key: string): JsonObject[] {
  const value = payload[key];
  if (!Array.isArray(value)) return [];
  return value.filter(
    (item): item is JsonObject =>
      typeof item === "object" && item !== null && !Array.isArray(item),
  );
}

function safeDocumentValue(value: JsonValue): JsonValue {
  if (Array.isArray(value)) return value.map((item) => safeDocumentValue(item));
  if (typeof value !== "object" || value === null) return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(([key]) => !/(?:^id$|_id$|_ids$|checksum)/i.test(key))
      .map(([key, item]) => [key, safeDocumentValue(item)]),
  );
}

export function safeDocumentPresentation(payload: JsonObject): JsonObject {
  return safeDocumentValue(payload) as JsonObject;
}

function updateAt(items: JsonObject[], index: number, next: JsonObject): JsonObject[] {
  return items.map((item, itemIndex) => (itemIndex === index ? next : item));
}

function csv(event: ChangeEvent<HTMLInputElement>): string[] {
  return event.target.value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function defaultDocumentPayload(documentType: DocumentType): JsonObject | null {
  if (documentType === "brief") {
    return {
      id: newIdentifier("doc"),
      concept: "",
      audience: "general",
      language: "vi",
      genres: ["acoustic"],
      moods: ["hopeful"],
      tempo_bpm: 88,
      duration_seconds: 120,
      vocal: "duet",
      references: [],
      exclusions: [],
      user_lyrics: null,
      lyrics_rights: "user_original",
      style_description: "",
    };
  }
  if (documentType === "blueprint") {
    return {
      id: newIdentifier("doc"),
      sections: [
        {
          id: newIdentifier("sec"),
          name: "Song",
          duration_seconds: 120,
          energy: 0.65,
          narrative_role: "Complete arc",
          instrumentation: ["acoustic guitar"],
          delivery: "intimate",
          transition: "resolve",
          is_climax: true,
        },
      ],
    };
  }
  if (documentType === "lyrics") {
    return {
      id: newIdentifier("doc"),
      language: "vi",
      source_rights: "user_original",
      lines: [],
    };
  }
  return null;
}

function BriefEditor({
  payload,
  onChange,
}: {
  payload: JsonObject;
  onChange: (payload: JsonObject) => void;
}) {
  const set = (key: string, value: JsonValue) => onChange({ ...payload, [key]: value });
  return (
    <div className="structured-form">
      <label className="wide-field">
        Song concept
        <textarea
          rows={3}
          value={text(payload, "concept")}
          onChange={(event) => set("concept", event.target.value)}
        />
      </label>
      <label>
        Audience
        <input
          value={text(payload, "audience")}
          onChange={(event) => set("audience", event.target.value)}
        />
      </label>
      <label>
        Language
        <input
          value={text(payload, "language")}
          onChange={(event) => set("language", event.target.value)}
        />
      </label>
      <label>
        Genres
        <input
          value={strings(payload, "genres").join(", ")}
          onChange={(event) => set("genres", csv(event))}
        />
      </label>
      <label>
        Moods
        <input
          value={strings(payload, "moods").join(", ")}
          onChange={(event) => set("moods", csv(event))}
        />
      </label>
      <label>
        Tempo (BPM)
        <input
          type="number"
          min={40}
          max={240}
          value={optionalNumber(payload, "tempo_bpm") ?? ""}
          onChange={(event) =>
            set("tempo_bpm", event.target.value === "" ? null : Number(event.target.value))
          }
        />
      </label>
      <label>
        Duration (seconds)
        <input
          type="number"
          min={20}
          max={900}
          value={numberValue(payload, "duration_seconds", 120)}
          onChange={(event) => set("duration_seconds", Number(event.target.value))}
        />
      </label>
      <label>
        Vocal direction
        <input
          value={text(payload, "vocal")}
          onChange={(event) => set("vocal", event.target.value)}
        />
      </label>
      <label>
        Lyrics rights
        <select
          value={text(payload, "lyrics_rights", "user_original")}
          onChange={(event) => set("lyrics_rights", event.target.value)}
        >
          <option value="user_original">User original</option>
          <option value="public_domain">Public domain</option>
          <option value="licensed">Licensed</option>
          <option value="unknown">Unknown</option>
        </select>
      </label>
      <label className="wide-field">
        Style traits
        <textarea
          rows={2}
          value={text(payload, "style_description")}
          onChange={(event) => set("style_description", event.target.value)}
        />
      </label>
      <label className="wide-field">
        User lyrics (optional)
        <textarea
          rows={4}
          value={text(payload, "user_lyrics")}
          onChange={(event) => set("user_lyrics", event.target.value || null)}
        />
      </label>
    </div>
  );
}

function BlueprintEditor({
  payload,
  onChange,
}: {
  payload: JsonObject;
  onChange: (payload: JsonObject) => void;
}) {
  const sections = objects(payload, "sections");
  const setSections = (next: JsonObject[]) => onChange({ ...payload, sections: next });
  return (
    <div className="repeatable-editor">
      {sections.map((section, index) => (
        <fieldset className="document-card" key={text(section, "id", String(index))}>
          <legend>Section {index + 1}</legend>
          <div className="structured-form">
            <label>
              Name
              <input
                value={text(section, "name")}
                onChange={(event) =>
                  setSections(updateAt(sections, index, { ...section, name: event.target.value }))
                }
              />
            </label>
            <label>
              Duration
              <input
                type="number"
                min={1}
                value={numberValue(section, "duration_seconds")}
                onChange={(event) =>
                  setSections(
                    updateAt(sections, index, {
                      ...section,
                      duration_seconds: Number(event.target.value),
                    }),
                  )
                }
              />
            </label>
            <label>
              Energy (0–1)
              <input
                type="number"
                min={0}
                max={1}
                step={0.05}
                value={numberValue(section, "energy")}
                onChange={(event) =>
                  setSections(
                    updateAt(sections, index, {
                      ...section,
                      energy: Number(event.target.value),
                    }),
                  )
                }
              />
            </label>
            <label>
              Narrative role
              <input
                value={text(section, "narrative_role")}
                onChange={(event) =>
                  setSections(
                    updateAt(sections, index, {
                      ...section,
                      narrative_role: event.target.value,
                    }),
                  )
                }
              />
            </label>
            <label>
              Instrumentation
              <input
                value={strings(section, "instrumentation").join(", ")}
                onChange={(event) =>
                  setSections(
                    updateAt(sections, index, {
                      ...section,
                      instrumentation: csv(event),
                    }),
                  )
                }
              />
            </label>
            <label>
              Delivery
              <input
                value={text(section, "delivery")}
                onChange={(event) =>
                  setSections(
                    updateAt(sections, index, { ...section, delivery: event.target.value }),
                  )
                }
              />
            </label>
            <label>
              Transition
              <input
                value={text(section, "transition")}
                onChange={(event) =>
                  setSections(
                    updateAt(sections, index, { ...section, transition: event.target.value }),
                  )
                }
              />
            </label>
            <label className="check-field">
              <input
                type="checkbox"
                checked={section.is_climax === true}
                onChange={(event) =>
                  setSections(
                    sections.map((item, itemIndex) => ({
                      ...item,
                      is_climax: itemIndex === index ? event.target.checked : false,
                    })),
                  )
                }
              />
              Climax
            </label>
          </div>
          <button
            className="quiet-button"
            type="button"
            disabled={sections.length === 1}
            onClick={() => setSections(sections.filter((_, itemIndex) => itemIndex !== index))}
          >
            Remove section
          </button>
        </fieldset>
      ))}
      <button
        className="secondary-button"
        type="button"
        onClick={() =>
          setSections([
            ...sections,
            {
              id: newIdentifier("sec"),
              name: "New section",
              duration_seconds: 20,
              energy: 0.5,
              narrative_role: "Develop the song",
              instrumentation: ["piano"],
              delivery: "measured",
              transition: "continue",
              is_climax: false,
            },
          ])
        }
      >
        Add section
      </button>
    </div>
  );
}

function LyricsEditor({
  payload,
  baseLockedIds,
  onChange,
}: {
  payload: JsonObject;
  baseLockedIds: ReadonlySet<string>;
  onChange: (payload: JsonObject) => void;
}) {
  const lines = objects(payload, "lines");
  const setLines = (next: JsonObject[]) => onChange({ ...payload, lines: next });
  return (
    <div className="repeatable-editor">
      <div className="structured-form compact-form">
        <label>
          Language
          <input
            value={text(payload, "language")}
            onChange={(event) => onChange({ ...payload, language: event.target.value })}
          />
        </label>
        <label>
          Source rights
          <select
            value={text(payload, "source_rights", "user_original")}
            onChange={(event) => onChange({ ...payload, source_rights: event.target.value })}
          >
            <option value="user_original">User original</option>
            <option value="public_domain">Public domain</option>
            <option value="licensed">Licensed</option>
            <option value="unknown">Unknown</option>
          </select>
        </label>
      </div>
      {lines.map((line, index) => {
        const lineId = text(line, "id", String(index));
        const protectedByBase = baseLockedIds.has(lineId);
        return (
          <fieldset className="document-card lyric-card" key={lineId}>
            <legend>Line {index + 1}</legend>
            <label>
              Section ID
              <input
                value={text(line, "section_id")}
                disabled={protectedByBase}
                onChange={(event) =>
                  setLines(
                    updateAt(lines, index, { ...line, section_id: event.target.value }),
                  )
                }
              />
            </label>
            <label>
              Lyric text
              <textarea
                rows={2}
                value={text(line, "text")}
                disabled={protectedByBase}
                onChange={(event) =>
                  setLines(updateAt(lines, index, { ...line, text: event.target.value }))
                }
              />
            </label>
            <label className="check-field">
              <input
                type="checkbox"
                checked={line.locked === true}
                onChange={(event) =>
                  setLines(
                    updateAt(lines, index, { ...line, locked: event.target.checked }),
                  )
                }
              />
              Lock this line
            </label>
            {protectedByBase ? (
              <p className="field-note">Save the unlock before changing this protected line.</p>
            ) : null}
            <button
              className="quiet-button"
              type="button"
              disabled={protectedByBase}
              onClick={() => setLines(lines.filter((_, itemIndex) => itemIndex !== index))}
            >
              Remove line
            </button>
          </fieldset>
        );
      })}
      <button
        className="secondary-button"
        type="button"
        onClick={() =>
          setLines([
            ...lines,
            {
              id: newIdentifier("lin"),
              section_id: "sec_verse_1",
              text: "New lyric line",
              locked: false,
            },
          ])
        }
      >
        Add lyric line
      </button>
    </div>
  );
}

export function lockedLineIds(payload: JsonObject | null): ReadonlySet<string> {
  if (payload === null) return new Set();
  return new Set(
    objects(payload, "lines")
      .filter((line) => line.locked === true)
      .map((line) => text(line, "id"))
      .filter(Boolean),
  );
}

export function DocumentPayloadEditor({
  documentType,
  payload,
  basePayload,
  onChange,
}: {
  documentType: DocumentType;
  payload: JsonObject;
  basePayload: JsonObject | null;
  onChange: (payload: JsonObject) => void;
}) {
  if (documentType === "brief") {
    return <BriefEditor payload={payload} onChange={onChange} />;
  }
  if (documentType === "blueprint") {
    return <BlueprintEditor payload={payload} onChange={onChange} />;
  }
  if (documentType === "lyrics") {
    return (
      <LyricsEditor
        payload={payload}
        baseLockedIds={lockedLineIds(basePayload)}
        onChange={onChange}
      />
    );
  }
  return (
    <div className="read-only-plan">
      <p>Generation plans are compiled contracts and remain read-only in this editor.</p>
      <pre>{JSON.stringify(safeDocumentPresentation(payload), null, 2)}</pre>
    </div>
  );
}
