import { useState } from "react";
import { Trash2, RotateCcw, Loader } from "lucide-react";
import type { CurriculumProposal } from "../../api/onboarding";
import { useGenerateCurriculum } from "../../api/onboarding";
import { MaterialsOffer } from "./MaterialsOffer";

export interface ReviewStepProps {
  curriculum: CurriculumProposal;
  goal: string;
  sourceIds: string[];
  onSourceIdsChange: (sourceIds: string[]) => void;
  onChange: (next: CurriculumProposal) => void;
  onNext: () => void;
}

export function ReviewStep({
  curriculum,
  goal,
  sourceIds,
  onSourceIdsChange,
  onChange,
  onNext,
}: ReviewStepProps) {
  const generateCurriculum = useGenerateCurriculum();
  const [change, setChange] = useState("");
  const first = curriculum.topics.find((t) => t.kcs.length > 0);
  // The branch Guru suggests starting with; naming it only helps when there is more than one.
  const start = curriculum.topics.length > 1 ? first : undefined;

  function handleSubjectNameChange(value: string) {
    onChange({
      ...curriculum,
      subject_name: value,
    });
  }

  function handleSubjectDescriptionChange(value: string) {
    onChange({
      ...curriculum,
      subject_description: value,
    });
  }

  function handleRemoveTopic(topicIndex: number) {
    const newTopics = curriculum.topics.filter((_, i) => i !== topicIndex);
    onChange({
      ...curriculum,
      topics: newTopics,
    });
  }

  function handleEditTopic(topicIndex: number, key: "name" | "description", value: string) {
    const newTopics = curriculum.topics.map((topic, i) =>
      i === topicIndex ? { ...topic, [key]: value } : topic,
    );
    onChange({
      ...curriculum,
      topics: newTopics,
    });
  }

  function handleRemoveKC(topicIndex: number, kcIndex: number) {
    const newTopics = curriculum.topics.map((topic, i) => {
      if (i === topicIndex) {
        return {
          ...topic,
          kcs: topic.kcs.filter((_, j) => j !== kcIndex),
        };
      }
      return topic;
    });
    onChange({
      ...curriculum,
      topics: newTopics,
    });
  }

  function handleEditKC(
    topicIndex: number,
    kcIndex: number,
    key: "name" | "description",
    value: string,
  ) {
    const newTopics = curriculum.topics.map((topic, i) => {
      if (i === topicIndex) {
        return {
          ...topic,
          kcs: topic.kcs.map((kc, j) => (j === kcIndex ? { ...kc, [key]: value } : kc)),
        };
      }
      return topic;
    });
    onChange({
      ...curriculum,
      topics: newTopics,
    });
  }

  function handleRegenerate() {
    const wanted = change.trim();
    generateCurriculum.mutate(
      {
        goal,
        sourceIds: null,
        ...(wanted && { change: wanted, proposalId: curriculum.proposal_id }),
      },
      {
        onSuccess: (fresh) => {
          onChange(fresh);
          setChange("");
        },
      },
    );
  }

  const isNextDisabled =
    // With nothing mapped there would be no first lesson.
    !curriculum.subject_name.trim() || !first;

  return (
    <div className="flex w-full flex-col gap-6">
      <div className="flex flex-col gap-2">
        <h1 className="text-h1">Review your curriculum</h1>
        <p className="text-caption text-base-content/70">
          This is where Guru would start. Rename or remove anything, or say what to change.
        </p>
      </div>

      {(start || curriculum.left_out) && (
        <dl className="border-l-accent bg-base-100 border-base-300 rounded-box flex flex-col gap-3 border border-l-4 p-4">
          {start && (
            <div>
              <dt className="text-caption text-base-content/70">Start with</dt>
              <dd className="text-body font-medium">{start.name}</dd>
            </div>
          )}
          {curriculum.left_out && (
            <div>
              <dt className="text-caption text-base-content/70">Left out</dt>
              <dd className="text-body">{curriculum.left_out}</dd>
            </div>
          )}
        </dl>
      )}

      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          handleRegenerate();
        }}
      >
        <label htmlFor="map-change" className="text-body font-medium">
          Want something different?
        </label>
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            id="map-change"
            value={change}
            maxLength={500}
            onChange={(e) => setChange(e.target.value)}
            disabled={generateCurriculum.isPending}
            placeholder="e.g. Start with the history, and skip the maths"
            className="input input-bordered text-body w-full sm:flex-1"
          />
          <button
            type="submit"
            disabled={generateCurriculum.isPending}
            className="btn btn-outline gap-1"
          >
            {generateCurriculum.isPending ? (
              <Loader size={16} className="animate-spin" aria-hidden />
            ) : (
              <RotateCcw size={16} aria-hidden />
            )}
            {generateCurriculum.isPending
              ? "Redrawing…"
              : change.trim()
                ? "Change the map"
                : "Try again"}
          </button>
        </div>
        <p className="text-caption text-base-content/70">
          Redrawing the map replaces any edits you made below.
        </p>
        {generateCurriculum.isError && (
          <p role="alert" className="text-caption text-error">
            Couldn't redraw the map. The one below is unchanged.
          </p>
        )}
      </form>

      <div className="flex flex-col gap-6">
        {/* Subject Card */}
        <div className="rounded-box bg-base-100 border-base-300 border p-4">
          <div className="flex flex-col gap-3">
            <p className="text-body font-medium">Subject</p>
            <input
              type="text"
              value={curriculum.subject_name}
              onChange={(e) => handleSubjectNameChange(e.target.value)}
              placeholder="Subject name"
              className="input input-bordered text-body"
            />
            <textarea
              value={curriculum.subject_description}
              onChange={(e) => handleSubjectDescriptionChange(e.target.value)}
              placeholder="Subject description (optional)"
              className="textarea textarea-bordered text-body resize-none"
              rows={2}
            />
          </div>
        </div>

        {/* Topics Card */}
        <div className="rounded-box bg-base-100 border-base-300 border p-4">
          <div className="flex flex-col gap-3">
            <p className="text-body font-medium">Topics ({curriculum.topics.length})</p>

            {curriculum.topics.length === 0 && (
              <p className="text-caption text-base-content/70">No topics yet.</p>
            )}

            {curriculum.topics.map((topic, topicIndex) => (
              <div
                key={topicIndex}
                className="flex flex-col gap-3 rounded-field border border-base-300 bg-base-200 p-3"
              >
                {/* Topic Header */}
                <div className="flex items-center justify-between gap-2">
                  <input
                    type="text"
                    value={topic.name}
                    onChange={(e) => handleEditTopic(topicIndex, "name", e.target.value)}
                    placeholder="Topic name"
                    className="input input-sm input-bordered text-body flex-1"
                  />
                  <button
                    onClick={() => handleRemoveTopic(topicIndex)}
                    className="btn btn-ghost btn-sm"
                    title="Remove topic"
                  >
                    <Trash2 size={16} />
                  </button>
                </div>

                {/* Topic Description */}
                <textarea
                  value={topic.description}
                  onChange={(e) => handleEditTopic(topicIndex, "description", e.target.value)}
                  placeholder="Topic description"
                  className="textarea textarea-sm textarea-bordered text-body resize-none"
                  rows={2}
                />

                {/* Knowledge Components */}
                <div className="flex flex-col gap-2">
                  <p className="text-caption text-base-content/70">
                    {topic.kcs.length === 0
                      ? "Not mapped yet. Guru maps it when you get there, or when you ask."
                      : `Knowledge components (${topic.kcs.length})`}
                  </p>

                  {topic.kcs.map((kc, kcIndex) => (
                    <div
                      key={kcIndex}
                      className="flex flex-col gap-2 rounded-field border border-base-300/50 bg-base-100 p-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <input
                          type="text"
                          value={kc.name}
                          onChange={(e) =>
                            handleEditKC(topicIndex, kcIndex, "name", e.target.value)
                          }
                          placeholder="KC name"
                          className="input input-xs input-bordered text-body flex-1"
                        />
                        <button
                          onClick={() => handleRemoveKC(topicIndex, kcIndex)}
                          className="btn btn-ghost btn-xs"
                          title="Remove KC"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                      <textarea
                        value={kc.description}
                        onChange={(e) =>
                          handleEditKC(topicIndex, kcIndex, "description", e.target.value)
                        }
                        placeholder="KC description"
                        className="textarea textarea-xs textarea-bordered text-body resize-none"
                        rows={1}
                      />
                      {kc.evidence && kc.evidence !== "written" && (
                        <p className="text-caption text-base-content/70">
                          {kc.evidence === "photo"
                            ? "Something you do. You show it with a photo."
                            : "Something you do. Guru can teach it, but can't check it yet."}
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      <MaterialsOffer value={sourceIds} onChange={onSourceIdsChange} />

      <div className="flex justify-end">
        <button
          onClick={onNext}
          disabled={isNextDisabled || generateCurriculum.isPending}
          className="btn btn-primary"
        >
          Next
        </button>
      </div>
    </div>
  );
}
