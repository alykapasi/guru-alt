import { useState } from "react";
import { useAttemptPhotos, useDeletePhoto, type AttemptPhoto } from "../../api/photos";
import { PhotoThumb } from "../PhotoThumb";

function PhotoRow({ photo }: { photo: AttemptPhoto }) {
  const remove = useDeletePhoto();
  const [asking, setAsking] = useState(false);
  const taken = new Date(photo.created_at).toLocaleDateString();
  return (
    <li className="flex items-center gap-4">
      <PhotoThumb path={photo.file_path} alt={`Photo you sent on ${taken}`} />
      <div className="flex flex-col items-start gap-1">
        <p className="text-body">
          {taken} · {photo.marked ? "checked" : "not checked yet"}
        </p>
        {asking ? (
          <>
            <p className="text-caption text-base-content/70">
              {photo.marked
                ? "The picture goes for good. What it was marked stays."
                : "The picture goes for good."}
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                className="btn btn-error btn-sm"
                disabled={remove.isPending}
                onClick={() => remove.mutate(photo.id)}
              >
                Delete photo
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setAsking(false)}
              >
                Keep it
              </button>
            </div>
          </>
        ) : (
          <button
            type="button"
            className="btn btn-ghost btn-sm text-error -ml-3"
            aria-label={`Delete the photo you sent on ${taken}`}
            onClick={() => setAsking(true)}
          >
            Delete…
          </button>
        )}
        {remove.isError && (
          <p role="alert" className="text-caption text-error">
            That photo couldn't be deleted. Try again.
          </p>
        )}
      </div>
    </li>
  );
}

/** Photos the learner sent of things they did (W8). Nothing at all until there is one. */
export function AttemptPhotos() {
  const { data: photos } = useAttemptPhotos();
  if (!photos || photos.length === 0) return null;
  return (
    <section className="bg-base-100 border-base-300 flex flex-col gap-4 rounded-box border p-6">
      <div>
        <h2 className="text-h2">Photos of your work</h2>
        <p className="text-caption text-base-content/70">
          Sent to be checked while practising. Kept until you delete them.
        </p>
      </div>
      <ul className="flex flex-col gap-4">
        {photos.map((p) => (
          <PhotoRow key={p.id} photo={p} />
        ))}
      </ul>
    </section>
  );
}
