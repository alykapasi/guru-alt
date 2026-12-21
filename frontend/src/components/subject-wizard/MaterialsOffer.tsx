import { useState } from "react";
import { Upload } from "lucide-react";
import { useAllSources } from "../../api/hooks";
import { UploadForm } from "../uploads/UploadForm";
import { LoadMore } from "../LoadMore";

export interface MaterialsOfferProps {
  value: string[];
  onChange: (sourceIds: string[]) => void;
}

/** An add-on, offered once there is a map (W6): the subject is complete without it. Picking
 * files keeps the map and teaches it from those files only. */
export function MaterialsOffer({ value, onChange }: MaterialsOfferProps) {
  // `useAllSources`, not `useSources`. The two differ in what they mean by `undefined`: the
  // New Chat picker's hook reads it as "no subject chosen yet" and disables itself, so passing
  // it here meant the query never ran. The step rendered neither the list nor its own "no
  // materials yet" message — just a gap — and grounding a curriculum in your own document was
  // unreachable from the UI no matter how many you had uploaded.
  const sourcesQuery = useAllSources(undefined);
  const { data: sources, isLoading } = sourcesQuery;
  const [showUploadForm, setShowUploadForm] = useState(false);

  function toggleSource(id: string) {
    if (value.includes(id)) {
      onChange(value.filter((sid) => sid !== id));
    } else {
      onChange([...value, id]);
    }
  }

  return (
    <details className="rounded-box bg-base-100 border-base-300 border px-4 py-3">
      <summary className="text-body cursor-pointer font-medium">
        Want to limit this to your own material?
        {value.length > 0 && (
          <span className="text-caption text-base-content/70 ml-2 font-normal">
            {value.length} {value.length === 1 ? "file" : "files"} picked
          </span>
        )}
      </summary>
      <p className="text-caption text-base-content/70 pt-2 pb-4">
        Guru finds sources by itself, so you can skip this. If you pick files, Guru keeps this map
        and teaches it only from them. You can also add files later.
      </p>

      <div className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <p className="text-body font-medium">Your materials</p>
          <button
            type="button"
            onClick={() => setShowUploadForm(!showUploadForm)}
            className="btn btn-ghost btn-sm gap-1"
          >
            <Upload size={16} />
            Upload new
          </button>
        </div>

        {isLoading && <p className="text-caption text-base-content/70">Loading…</p>}

        {!isLoading && sources && sources.length === 0 && (
          <p className="text-caption text-base-content/70">No materials yet.</p>
        )}

        {!isLoading && sources && sources.length > 0 && (
          <div className="flex flex-col gap-1">
            {sources.map((source) => (
              <label
                key={source.id}
                className="text-body flex items-center gap-2 rounded-field border border-base-300 px-3 py-2 hover:bg-base-200 transition-colors"
              >
                <input
                  type="checkbox"
                  className="checkbox checkbox-sm"
                  checked={value.includes(source.id)}
                  onChange={() => toggleSource(source.id)}
                />
                <span className="truncate">{source.origin}</span>
              </label>
            ))}
            <LoadMore
              hasNextPage={sourcesQuery.hasNextPage}
              isFetchingNextPage={sourcesQuery.isFetchingNextPage}
              fetchNextPage={sourcesQuery.fetchNextPage}
            />
          </div>
        )}

        {showUploadForm && (
          <div className="border-base-300 rounded-box border p-4 bg-base-100">
            <UploadForm subjects={[]} />
          </div>
        )}
      </div>
    </details>
  );
}
