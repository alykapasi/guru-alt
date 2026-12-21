import { MathText } from "../content/MathText";
import { useKC } from "../../api/hooks";
import { RichText } from "../content/RichText";
import { FlashcardPanel } from "./FlashcardPanel";
import { GroundingNote } from "./GroundingNote";
import { PerformancePanel } from "./PerformancePanel";
import { RoundEnd } from "./RoundEnd";
import type { ItemEvent } from "../../api/sse";

/** The persistent side panel next to a guided-practice session's transcript — the current
 * practice item plus its outcome once the workflow ends (see MASTERPLAN's gamification
 * decision: a clear, understated success state, not a celebratory animation). */
export function ItemPanel({
  item,
  detail,
  onRate,
  onSendPhotos,
  ratingDisabled = false,
  finished = false,
  subjectId = null,
  questionHeld = false,
}: {
  item: ItemEvent | null;
  detail: string | null;
  onRate: (rating: number) => void;
  onSendPhotos: (photoIds: string[]) => void;
  /** The round is over — graded, skipped, or found finished on reopening. */
  finished?: boolean;
  /** The session's subject, where the next question comes from. */
  subjectId?: string | null;
  /** A turn is already in flight, so `onRate` would be swallowed — see Session.tsx. */
  ratingDisabled?: boolean;
  /** The lesson has not reached its question yet, so the card does not show it early. */
  questionHeld?: boolean;
}) {
  const kcId = item?.kcs[0]?.kc_id;
  const { data: kc } = useKC(kcId);

  return (
    <div className="bg-base-200 flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-4 lg:p-5">
      {/* Reopened after it ended there is no question left to show, only what comes next. */}
      {(item || !finished) && (
        <section className="bg-base-100 border-base-300 border-l-accent shadow-sheet rounded-box flex flex-col gap-3 border border-l-4 p-5">
          {/* No highlighter here: the lesson's own Your turn block carries it, and it marks one
              thing per screen. The accent rule says the same thing more quietly. */}
          <h3 className="text-eyebrow">Your turn</h3>
          {!item ? (
            <p className="text-caption text-base-content/70">Preparing your practice…</p>
          ) : questionHeld ? (
            <p className="text-body text-base-content/70">
              Your question comes at the end of the lesson. Read on, then answer it here.
            </p>
          ) : (
            <div className="flex flex-col gap-3">
              <p className="text-caption text-base-content/70">
                <MathText>{kc?.name ?? "…"}</MathText>
              </p>
              {item.item_type === "flashcard" ? (
                // Keyed on item.id so a new flashcard remounts FlashcardPanel fresh — its local
                // `back`/`busy` state must not survive a prop change, or the next card renders
                // beside the previous one's revealed answer (same remount-on-id rationale as
                // App.tsx's ChatRoute/SessionRoute).
                <FlashcardPanel
                  key={item.id}
                  item={item}
                  onRate={onRate}
                  disabled={ratingDisabled}
                />
              ) : item.item_type === "performance" && !finished ? (
                <PerformancePanel
                  key={item.id}
                  item={item}
                  onSendPhotos={onSendPhotos}
                  onRate={onRate}
                  disabled={ratingDisabled}
                />
              ) : (
                <RichText content={item.stem} />
              )}
              {kc?.grounding && <GroundingNote grounding={kc.grounding} />}
            </div>
          )}
        </section>
      )}
      {(detail === "mastered" || detail === "reported" || detail === "capped" || finished) && (
        <RoundEnd detail={detail} subjectId={subjectId} />
      )}
    </div>
  );
}
