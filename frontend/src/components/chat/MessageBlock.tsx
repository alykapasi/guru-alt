import { useState } from "react";
import { Sprout } from "lucide-react";
import { RichText } from "../content/RichText";
import { CoverageChip, type Coverage } from "./CoverageChip";
import type { Citation } from "../../api/sse";
import { LessonBlocks } from "../lessons/LessonBlocks";
import type { LessonBlock } from "../lessons/parseBlocks";
import { replyParts } from "./replyParts";

/** The study-desk transcript (docs/DESIGN.md): what Guru teaches arrives as a sheet of paper on
 * the desk, marked by a small Guru seal on its top edge; what the learner said is a tinted note
 * on the right, at full contrast, because it is their own words and not secondary text.
 *
 * The tutor's side goes through the shared renderer, so a derivation, a table, or a code
 * sample arrives as the thing it is rather than as its source syntax (S53). The learner's own
 * message deliberately does not: showing someone's message back to them with their asterisks
 * turned into emphasis means they can no longer see what they actually sent.
 */
export function MessageBlock({
  role,
  content,
  streaming = false,
  adminAttributed = false,
  citations = [],
  onCitationClick,
  coverage = null,
  sourceCount = 0,
  interrupted = null,
  blocks = null,
  shownBlocks,
  shownParts = 1,
  onShowParts,
}: {
  role: string;
  content: string;
  streaming?: boolean;
  adminAttributed?: boolean;
  citations?: Citation[];
  onCitationClick?: (citation: Citation) => void;
  coverage?: Coverage | null;
  sourceCount?: number;
  /** How the reply was cut short, if it was (S47): `stopped` or `timed_out`. */
  interrupted?: string | null;
  /** A presented lesson's blocks; when there are any they are shown instead of the prose. */
  blocks?: LessonBlock[] | null;
  /** How many of those blocks are on the page (focus mode reveals them one at a time). */
  shownBlocks?: number;
  /** How many parts of an over-long reply start open: what the learner had already opened while
   * it was being written. */
  shownParts?: number;
  onShowParts?: (shown: number) => void;
}) {
  const [open, setOpen] = useState(shownParts);
  if (role === "user") {
    return (
      <div className="animate-enter flex flex-col items-end gap-1">
        {adminAttributed && <span className="text-caption text-base-content/70">Admin</span>}
        <p className="text-body bg-primary/10 rounded-box max-w-[85%] rounded-br-md px-4 py-2.5 whitespace-pre-wrap sm:max-w-[75%]">
          {content}
        </p>
      </div>
    );
  }

  if (blocks && blocks.length > 0) {
    return (
      <article aria-label="Guru" className="flex flex-col gap-3">
        {adminAttributed && (
          <span className="text-caption text-base-content/70">Reply to admin</span>
        )}
        <LessonBlocks
          blocks={blocks}
          shown={shownBlocks}
          streaming={streaming}
          citations={citations}
          onCitationClick={onCitationClick}
        />
        {!streaming && <CoverageChip coverage={coverage} sourceCount={sourceCount} />}
      </article>
    );
  }

  // Nothing the tutor wrote is lost: past the limit it waits behind Keep going (W9).
  const parts = replyParts(content);
  const more = parts.length > open;

  return (
    <article
      aria-label="Guru"
      className="animate-enter bg-base-100 border-base-300/70 shadow-sheet rounded-box relative mt-2 border px-5 pt-6 pb-5"
    >
      <span
        aria-hidden="true"
        className="bg-primary text-primary-content ring-base-200 absolute -top-3 left-5 flex size-6 items-center justify-center rounded-full ring-4"
      >
        <Sprout size={13} strokeWidth={2} />
      </span>
      <div className="text-base-content min-w-0">
        {adminAttributed && (
          <span className="text-caption text-base-content/70">Reply to admin</span>
        )}
        <div className="flex flex-col gap-3.5">
          {parts.slice(0, open).map((part, i) => (
            <RichText
              key={i}
              content={part}
              citations={citations}
              onCitationClick={onCitationClick}
            />
          ))}
        </div>
        {more && (
          <button
            type="button"
            className="btn btn-outline btn-sm mt-4"
            onClick={() => {
              setOpen(open + 1);
              onShowParts?.(open + 1);
            }}
          >
            Keep going
          </button>
        )}
        {streaming && !more && <span className="text-primary animate-pulse">▍</span>}
        {interrupted === "stopped" && <p className="text-caption text-base-content/70">Stopped</p>}
        {interrupted === "timed_out" && (
          <p className="text-caption text-base-content/70">
            This reply took too long and was cut off.
          </p>
        )}
        {!streaming && <CoverageChip coverage={coverage} sourceCount={sourceCount} />}
      </div>
    </article>
  );
}
