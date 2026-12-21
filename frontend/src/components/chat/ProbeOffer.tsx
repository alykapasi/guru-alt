import { MathText } from "../content/MathText";
import { useState } from "react";
import { useAnswerItem, useDecideProbe, useSetPreference } from "../../api/hooks";
import type { components } from "../../api/schema";
import { AnswerForm } from "../lessons/AnswerForm";
import { RichText } from "../content/RichText";

type Offer = components["schemas"]["ProbeOfferRead"];

/** "This may be down to X. Want to check it?" (W3, W9). One wrong answer cannot say which earlier
 * idea is missing, so Guru asks one question about the likeliest. It is a side step: declining,
 * or ignoring it, leaves the lesson exactly as it was. */
export function ProbeOffer({ offer }: { offer: Offer }) {
  const decide = useDecideProbe(offer.offer_id);
  const answer = useAnswerItem();
  const setPreference = useSetPreference();
  const [attemptId] = useState(() => crypto.randomUUID());
  const item = decide.data?.item;
  const name = <MathText>{offer.kc_name}</MathText>;

  if (decide.variables === "decline" && !decide.isError) return null;

  return (
    <section
      aria-label={`Check ${offer.kc_name}`}
      className="border-base-300 flex flex-col gap-3 border-t pt-3"
    >
      {!item ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <p className="text-body">
            {offer.auto ? (
              <>Guru wants to check {name} too, as you asked it to.</>
            ) : (
              <>This may be down to {name}. Want to check it?</>
            )}
          </p>
          <button
            type="button"
            className="btn btn-outline btn-sm"
            disabled={decide.isPending || decide.isSuccess}
            onClick={() => decide.mutate("accept")}
          >
            {decide.isPending ? "Writing a question…" : "Check it"}
          </button>
          {!offer.auto && !decide.isPending && !decide.isSuccess && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => decide.mutate("decline")}
            >
              Not now
            </button>
          )}
        </div>
      ) : (
        <>
          <p className="text-caption text-base-content/70">A quick check on {name}</p>
          <RichText content={item.stem} />
          {answer.data ? (
            <p role="status" className="text-body">
              {answer.data.correct ? (
                <>You have {name}, so it isn't what tripped you up.</>
              ) : (
                <>{name} needs some work too. Your plan takes that into account.</>
              )}
            </p>
          ) : (
            <AnswerForm
              quiet
              item={item}
              pending={answer.isPending}
              onAnswer={(response) => answer.mutate({ itemId: item.id, response, attemptId })}
            />
          )}
        </>
      )}
      {decide.isSuccess && decide.variables === "accept" && !item && (
        <p className="text-caption text-base-content/70">
          There's no question for that yet. Guru will come back to it.
        </p>
      )}
      {(decide.isError || answer.isError) && (
        <p role="alert" className="text-caption text-error">
          That didn't go through. Try again.
        </p>
      )}
      {offer.offer_auto_switch && answer.data && (
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-caption text-base-content/70">
            {setPreference.isSuccess
              ? "Guru will check like this on its own. You can change it on your Account page."
              : "Should Guru check like this without asking?"}
          </p>
          {!setPreference.isSuccess && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={setPreference.isPending}
              onClick={() => setPreference.mutate({ key: "auto_probe", value: "on" })}
            >
              Yes, from now on
            </button>
          )}
        </div>
      )}
    </section>
  );
}
