import { useEffect, useRef, useState } from "react";
import { ArrowUp, Bot, MessageCircle, Square } from "lucide-react";

export function Composer({
  disabled,
  onSend,
  fixedMode,
  placeholder = "Message Guru…",
  streaming = false,
  onStop,
  focus = false,
}: {
  disabled: boolean;
  onSend: (content: string, mode: "chat" | "agentic" | "workflow") => void;
  /** Skips the mode toggle and always sends this mode — for single-purpose composers like the
   * guided-practice session, where "chat vs. agentic" isn't a choice the learner makes. */
  fixedMode?: "chat" | "agentic" | "workflow";
  placeholder?: string;
  /** A reply is being written; with `onStop`, Send becomes Stop (S47). */
  streaming?: boolean;
  onStop?: () => void;
  /** Put the cursor in the box, keeping whatever is typed: the learner has just chosen what to
   * write about, and choosing again (a new `placeholder`) puts it back. */
  focus?: boolean;
}) {
  const [content, setContent] = useState("");
  const [mode, setMode] = useState<"chat" | "agentic">("chat");

  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (focus) box.current?.focus();
  }, [focus, placeholder]);

  function submit() {
    const trimmed = content.trim();
    if (!trimmed || disabled) return;
    onSend(trimmed, fixedMode ?? mode);
    setContent("");
  }

  return (
    <div className="px-4 pt-2 pb-4 sm:px-6">
      <div className="bg-base-100 border-base-300 shadow-sheet rounded-box focus-within:border-primary focus-within:ring-primary mx-auto focus-within:ring-1 flex w-full max-w-3xl flex-col gap-1 border p-2 transition-colors">
        {!fixedMode && (
          <div className="flex items-center gap-1">
            <button
              type="button"
              aria-pressed={mode === "chat"}
              onClick={() => setMode("chat")}
              className={`text-caption flex items-center gap-1.5 rounded-full px-2.5 py-1 transition-colors ${
                mode === "chat"
                  ? "bg-primary/10 text-primary"
                  : "text-base-content/70 hover:bg-base-200"
              }`}
            >
              <MessageCircle size={14} />
              Chat
            </button>
            <button
              type="button"
              aria-pressed={mode === "agentic"}
              onClick={() => setMode("agentic")}
              className={`text-caption flex items-center gap-1.5 rounded-full px-2.5 py-1 transition-colors ${
                mode === "agentic"
                  ? "bg-primary/10 text-primary"
                  : "text-base-content/70 hover:bg-base-200"
              }`}
            >
              <Bot size={14} />
              Agentic
            </button>
          </div>
        )}
        <div className="flex items-end gap-2">
          <textarea
            name="message"
            aria-label="Message"
            ref={box}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
            disabled={disabled}
            rows={1}
            placeholder={placeholder}
            className="text-body placeholder:text-base-content/60 field-sizing-content max-h-40 min-h-11 flex-1 resize-none bg-transparent px-2 py-2 outline-none disabled:opacity-60"
          />
          {streaming && onStop ? (
            <button
              type="button"
              onClick={onStop}
              className="btn btn-square btn-sm size-10"
              aria-label="Stop"
            >
              <Square size={16} />
            </button>
          ) : (
            <button
              type="button"
              onClick={submit}
              disabled={disabled || !content.trim()}
              className="btn btn-primary btn-square size-10"
              aria-label="Send"
            >
              <ArrowUp size={18} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
