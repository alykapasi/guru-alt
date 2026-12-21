import { useState } from "react";
import { useSubjects } from "../../api/hooks";
import { SubjectPicker } from "../SubjectPicker";
import { SubjectMasteryView } from "./SubjectMasteryView";

export function MasterySection() {
  const { data: subjects } = useSubjects();
  const [pickedId, setPickedId] = useState<string | null>(null);
  const selectedId = pickedId ?? subjects?.[0]?.id ?? null;

  return (
    <section aria-labelledby="map" className="flex flex-col gap-5">
      <h2 id="map" className="text-h2">
        Your map
      </h2>
      {!subjects || subjects.length === 0 ? (
        <p className="text-caption text-base-content/70">No subjects yet.</p>
      ) : (
        <>
          <SubjectPicker subjects={subjects} selectedId={selectedId} onSelect={setPickedId} />
          {selectedId && <SubjectMasteryView key={selectedId} subjectId={selectedId} />}
        </>
      )}
    </section>
  );
}
