import { useContext, useState } from "react";
import { Eye } from "lucide-react";
import { RichText } from "../content/RichText";
import type { Citation } from "../../api/sse";
import { BLOCK_LABEL } from "./lessonBlocks";
import type { LessonBlock } from "./lessonBlocks";
import { LessonViewContext } from "./lessonView";

type Cite = { citations?: Citation[]; onCitationClick?: (c: Citation) => void };

/** A worked example's steps on a line, the last one held back behind "Show this step" so the
 * learner predicts it before reading it (docs/DESIGN.md "Lesson blocks"). Held back only once
 * the example is complete: a step still being written is not one to predict yet. */
function Steps({ steps, holdLast, ...cite }: { steps: string[]; holdLast: boolean } & Cite) {
  const [revealed, setRevealed] = useState(false);
  const { onRevealStep } = useContext(LessonViewContext);
  const hidden = holdLast && steps.length > 1 && !revealed;
  return (
    <ol className="border-base-300 ml-3 flex flex-col gap-4 border-l-2 pl-6">
      {steps.map((step, i) =>
        hidden && i === steps.length - 1 ? (
          <li key={i} className="relative">
            <span className="bg-base-100 border-base-300 text-base-content/70 absolute top-0.5 -left-[2.4rem] grid size-7 place-items-center rounded-full border-2 text-[0.8125rem] font-bold">
              {i + 1}
            </span>
            <button
              type="button"
              onClick={() => {
                setRevealed(true);
                onRevealStep?.();
              }}
              className="border-base-content/30 text-base-content/70 hover:border-primary hover:text-base-content rounded-field flex items-center gap-2 border-[1.5px] border-dashed px-4 py-2.5 font-semibold transition-colors"
            >
              <Eye size={16} aria-hidden />
              Show this step
            </button>
            <p className="text-caption text-base-content/70 mt-1.5">
              Try to say it yourself first.
            </p>
          </li>
        ) : (
          <li key={i} className="relative">
            <span className="bg-primary text-primary-content absolute top-0.5 -left-[2.4rem] grid size-7 place-items-center rounded-full text-[0.8125rem] font-bold">
              {i + 1}
            </span>
            <RichText content={step} {...cite} />
          </li>
        ),
      )}
    </ol>
  );
}

/** One block as its own sheet: idea and example on paper, your turn under the highlighter. */
function Block({
  block,
  complete,
  streaming,
  ...cite
}: { block: LessonBlock; complete: boolean; streaming: boolean } & Cite) {
  const check = block.kind === "check";
  return (
    <section
      aria-label={BLOCK_LABEL[block.kind]}
      className={`animate-enter bg-base-100 shadow-sheet rounded-box flex flex-col gap-3 border px-5 py-5 sm:px-6 ${
        check ? "border-base-300 border-l-accent border-l-4" : "border-base-300/70"
      }`}
    >
      <p className={`text-eyebrow ${check ? "" : "text-primary"}`}>
        <span className={check ? "hl" : undefined}>{BLOCK_LABEL[block.kind]}</span>
      </p>
      {block.title && <h2 className="text-h2">{block.title}</h2>}
      {block.body && (
        <RichText content={block.body} className={check ? "text-[1.1875rem]" : ""} {...cite} />
      )}
      {(block.steps?.length ?? 0) > 0 && (
        <Steps steps={block.steps ?? []} holdLast={complete} {...cite} />
      )}
      {streaming && <span className="text-primary animate-pulse">▍</span>}
    </section>
  );
}

/** A presented lesson as its blocks. `shown` limits how many are on the page — focus mode
 * reveals them one Continue at a time; everywhere else every block is shown. */
export function LessonBlocks({
  blocks,
  shown = blocks.length,
  streaming = false,
  ...cite
}: { blocks: LessonBlock[]; shown?: number; streaming?: boolean } & Cite) {
  const { skip = [] } = useContext(LessonViewContext);
  const visible = blocks.slice(0, Math.max(1, shown));
  return (
    <div className="flex flex-col gap-5">
      {visible.map((block, i) => {
        if (skip.includes(block.kind)) return null;
        // The block still being written is the last one parsed while the reply streams.
        const writing = streaming && i === blocks.length - 1;
        return <Block key={i} block={block} complete={!writing} streaming={writing} {...cite} />;
      })}
    </div>
  );
}
