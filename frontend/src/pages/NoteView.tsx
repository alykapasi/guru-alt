import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, History, Loader2, Pencil } from "lucide-react";
import {
  fetchNote,
  useEditNote,
  useNote,
  useRefreshNote,
  useSetFormat,
  type NoteFormat,
  type NoteViewName,
} from "../api/notes";
import { HistoryDrawer } from "../components/notes/HistoryDrawer";
import { RichText } from "../components/content/RichText";

const FORMAT_LABELS: Record<NoteFormat, string> = {
  outline: "Outline",
  narrative: "Narrative",
  mnemonic: "Mnemonics",
  worked_examples: "Worked examples",
};

// No @tailwindcss/typography plugin in this app — style the rendered markdown with our own
// type-scale classes rather than an unstyled (or unavailable) `prose` class.
export function NoteView() {
  const { topicId } = useParams();
  const id = topicId!;
  const [view, setView] = useState<NoteViewName>("focus");
  const { data: note, isPlaceholderData } = useNote(id, view);
  const refresh = useRefreshNote(id, view);
  const edit = useEditNote(id);
  const setFormat = useSetFormat(id, view);
  const [opening, setOpening] = useState(false);
  const [openFailed, setOpenFailed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [includeGenerated, setIncludeGenerated] = useState(false);
  // The revision this draft was written against — sent on save so a note that changed
  // underneath (a background refresh, another tab) is a conflict rather than a silent
  // overwrite. The editor stays open on that error, so the text is never lost.
  const [draftBase, setDraftBase] = useState<number | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const refreshedRef = useRef(new Set<NoteViewName>());

  // Catch-up on read: one auto-refresh for each view when it arrives stale (ref-guarded — the
  // invalidation after refresh refetches the note, which must not loop).
  useEffect(() => {
    if (
      note?.stale &&
      !isPlaceholderData &&
      !refreshedRef.current.has(view) &&
      !refresh.isPending
    ) {
      refreshedRef.current.add(view);
      refresh.mutate();
    }
  }, [note?.stale, isPlaceholderData, view, refresh]);

  /** Editing always starts from the whole note: saving a shortened one would lose the rest. */
  async function startEditing() {
    setOpening(true);
    setOpenFailed(false);
    try {
      const whole = await fetchNote(id, "full");
      setDraft(whole.learner_authored_md ?? whole.content_md ?? "");
      setIncludeGenerated(false);
      setDraftBase(whole.revision_ordinal);
      setView("full");
      setEditing(true);
    } catch {
      setOpenFailed(true);
    } finally {
      setOpening(false);
    }
  }

  if (!note) {
    return <p className="text-caption text-base-content/70">Loading…</p>;
  }

  return (
    <div className="flex flex-col gap-6">
      <Link to="/app/notes" className="btn btn-ghost btn-sm w-fit">
        <ArrowLeft size={16} /> All notes
      </Link>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-h1">{note.topic_name}</h1>
        <div className="flex items-center gap-2">
          <select
            aria-label="Note format"
            className="select select-sm"
            value={note.format ?? "auto"}
            onChange={(e) => {
              const v = e.target.value;
              setFormat.mutate(v === "auto" ? null : (v as NoteFormat));
            }}
          >
            <option value="auto">Auto ({FORMAT_LABELS[note.effective_format]})</option>
            {(Object.keys(FORMAT_LABELS) as NoteFormat[]).map((f) => (
              <option key={f} value={f}>
                {FORMAT_LABELS[f]}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setHistoryOpen(true)}
          >
            <History size={16} /> History
          </button>
          {note.content_md !== null && !editing && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={opening}
              onClick={() => void startEditing()}
            >
              <Pencil size={16} /> Edit
            </button>
          )}
        </div>
      </div>

      {!editing && (note.has_focus || view === "full") && (
        <div className="flex flex-wrap items-center gap-3">
          <div role="group" aria-label="How much to show" className="join">
            {(["focus", "full"] as const).map((v) => (
              <button
                key={v}
                type="button"
                aria-pressed={view === v}
                className={`btn btn-sm join-item ${view === v ? "btn-primary" : "btn-outline"}`}
                onClick={() => setView(v)}
              >
                {v === "focus" ? "Focus" : "Everything"}
              </button>
            ))}
          </div>
          <p className="text-caption text-base-content/70">
            {view === "focus"
              ? "What still needs work. Ideas you've mastered are cut to a line."
              : "Everything covered so far."}
          </p>
        </div>
      )}
      {openFailed && (
        <div role="alert" className="alert alert-error">
          Couldn't open your note for editing. Please try again.
        </div>
      )}

      {(refresh.isPending || setFormat.isPending) && (
        <div className="alert alert-info flex items-center gap-2">
          <Loader2 size={16} className="animate-spin" /> Updating your notes…
        </div>
      )}
      {edit.isError && (
        <div className="alert alert-error">
          {edit.error instanceof Error
            ? edit.error.message
            : "Your edit could not be saved. Please try again."}
        </div>
      )}

      {editing ? (
        <div className="flex flex-col gap-3">
          <p className="text-caption text-base-content/70">
            Your wording is saved exactly. Automatic additions stay separate until you include them.
          </p>
          {note.learner_authored_md !== null && note.generated_md && !includeGenerated && (
            <button
              type="button"
              className="btn btn-ghost btn-sm self-start"
              onClick={() => {
                setDraft(draft + "\n\n" + note.generated_md);
                setIncludeGenerated(true);
              }}
            >
              Include additions to edit them
            </button>
          )}
          <textarea
            aria-label="Your note"
            className="textarea textarea-bordered min-h-96 w-full font-mono"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
          <div className="flex gap-2">
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={edit.isPending || draft.trim().length === 0}
              onClick={() =>
                edit.mutate(
                  { contentMd: draft, expectedRevisionOrdinal: draftBase, includeGenerated },
                  { onSuccess: () => setEditing(false) },
                )
              }
            >
              {edit.isPending ? "Saving…" : "Save"}
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setEditing(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : note.content_md !== null ? (
        <article className="flex flex-col gap-6">
          {note.learner_authored_md !== null ? (
            <>
              <section aria-label="Your exact notes">
                <RichText content={note.learner_authored_md} />
              </section>
              {note.generated_md && (
                <section
                  aria-label="Automatic additions and suggestions"
                  className="border-base-300 border-t pt-6"
                >
                  <RichText content={note.generated_md} />
                </section>
              )}
            </>
          ) : (
            <RichText content={note.content_md} />
          )}
        </article>
      ) : (
        !refresh.isPending && (
          <p className="text-base-content/70">
            No notes for this topic yet — they'll appear automatically once you've studied it.
          </p>
        )
      )}

      <HistoryDrawer
        topicId={id}
        expectedRevisionOrdinal={note.revision_ordinal}
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
      />
    </div>
  );
}
