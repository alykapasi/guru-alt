import { useNavigate } from "react-router-dom";
import { useCreateConversation } from "../../api/hooks";
import { Doors } from "./Doors";

/** The ways to begin from outside a chat: choosing one opens a new chat already started on it. */
export function WaysIn({ subjectId }: { subjectId: string | undefined }) {
  const create = useCreateConversation();
  const navigate = useNavigate();
  return (
    <>
      <Doors
        marked={subjectId !== undefined}
        disabled={create.isPending}
        onPick={(door) =>
          create.mutate(
            { subject_id: subjectId },
            { onSuccess: (created) => navigate(`/app/chat/${created.id}?door=${door}`) },
          )
        }
      />
      {create.isError && (
        <p role="alert" className="text-caption text-error">
          That didn't open. Try again.
        </p>
      )}
    </>
  );
}
