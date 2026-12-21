import { useNavigate } from "react-router-dom";
import { useCreateConversation } from "../api/hooks";

/** Opens a guided-practice session on a subject's active step, titled after it so it reads
 * sensibly in the conversation history. Shared by the plan and by Today's next-up card. */
export function useStartPractice(subjectId: string, kcName: string | undefined) {
  const navigate = useNavigate();
  const createConversation = useCreateConversation();
  return {
    start: () =>
      createConversation.mutate(
        {
          subject_id: subjectId,
          kind: "session",
          title: kcName ? `Practice: ${kcName}` : undefined,
        },
        { onSuccess: (created) => navigate(`/app/lessons/session/${created.id}`) },
      ),
    pending: createConversation.isPending,
  };
}
