import { useId, useState } from "react";
import { Camera, Loader, X } from "lucide-react";
import { RichText } from "../content/RichText";
import { PhotoThumb } from "../PhotoThumb";
import type { ItemEvent } from "../../api/sse";
import {
  MAX_PHOTOS,
  PHOTO_TYPES,
  useAddPhoto,
  useAttemptPhotos,
  useDeletePhoto,
} from "../../api/photos";
import { PERFORMANCE_RATINGS } from "../../lib/flashcardRatings";

/** A task to do away from the screen (W8): do it, photograph the result, have it checked.
 *
 * What will be checked is shown before the attempt, since it is the standard and not the
 * answer. Saying how it went is always possible, and the panel says plainly that it counts for
 * nothing; for a skill Guru has no way to check it is the only thing on offer.
 *
 * The photos are the server's, not this component's, so one added and then left is still here
 * after a reload, and one that did not show enough stays to be added to. */
export function PerformancePanel({
  item,
  onSendPhotos,
  onRate,
  disabled = false,
}: {
  item: ItemEvent;
  onSendPhotos: (photoIds: string[]) => void;
  onRate: (rating: number) => void;
  /** A turn is in flight or practice is paused, so anything sent would be lost. */
  disabled?: boolean;
}) {
  const inputId = useId();
  const criteria = item.presentation?.criteria ?? [];
  const judged = item.presentation?.shown_by === "photo";
  const [rating, setRating] = useState(false);
  const { data } = useAttemptPhotos();
  const add = useAddPhoto(item.id);
  const remove = useDeletePhoto();
  const photos = (data ?? []).filter((p) => p.item_id === item.id && !p.marked).reverse();

  return (
    <div className="flex flex-col gap-4">
      <RichText content={item.stem} className="text-base-content/90" />
      {criteria.length > 0 && (
        <div className="flex flex-col gap-1">
          <p className="text-caption font-medium">
            {judged ? "What the photo needs to show" : "What to aim for"}
          </p>
          <ul className="text-body list-disc pl-5">
            {criteria.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </div>
      )}

      {judged ? (
        <div className="flex flex-col gap-3">
          {photos.length > 0 && (
            <ul aria-label="Your photos" className="flex flex-wrap gap-2">
              {photos.map((photo, i) => (
                <li key={photo.id} className="relative">
                  <PhotoThumb path={photo.file_path} alt={`Photo ${i + 1} of your attempt`} />
                  <button
                    type="button"
                    className="btn btn-circle btn-xs absolute -top-2 -right-2"
                    aria-label={`Remove photo ${i + 1}`}
                    disabled={disabled || remove.isPending}
                    onClick={() => remove.mutate(photo.id)}
                  >
                    <X size={12} aria-hidden />
                  </button>
                </li>
              ))}
            </ul>
          )}
          {photos.length < MAX_PHOTOS && (
            <>
              {/* The label is the button; the input stays focusable and carries the ring. */}
              <input
                id={inputId}
                type="file"
                accept={PHOTO_TYPES}
                className="peer sr-only"
                disabled={disabled || add.isPending}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = ""; // so the same file can be chosen again
                  if (file) add.mutate(file);
                }}
              />
              <label
                htmlFor={inputId}
                className="btn btn-outline peer-focus-visible:outline-primary peer-disabled:btn-disabled gap-2 self-start peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2"
              >
                {add.isPending ? (
                  <Loader size={16} className="animate-spin" aria-hidden />
                ) : (
                  <Camera size={16} aria-hidden />
                )}
                {add.isPending
                  ? "Adding…"
                  : photos.length > 0
                    ? "Add another photo"
                    : "Add a photo"}
              </label>
            </>
          )}
          {add.isError && (
            <p role="alert" className="text-caption text-error">
              {add.error.message}
            </p>
          )}
          {photos.length > 0 && (
            <button
              type="button"
              className="btn btn-primary self-start"
              disabled={disabled || add.isPending || remove.isPending}
              onClick={() => onSendPhotos(photos.map((p) => p.id))}
            >
              {photos.length > 1 ? "Check my photos" : "Check my photo"}
            </button>
          )}
          <p className="text-caption text-base-content/70">
            An AI model checks it. Location and camera details are removed first, and you can delete
            the photo from your Library.
          </p>
        </div>
      ) : (
        <p className="text-caption text-base-content/70">
          Guru can't check this yet. You can still say how it went.
        </p>
      )}

      {judged && !rating ? (
        <button
          type="button"
          className="btn btn-ghost btn-sm self-start"
          onClick={() => setRating(true)}
        >
          I did it, but have no photo
        </button>
      ) : (
        <div className="flex flex-col gap-2">
          <p className="text-caption font-medium">How did it go?</p>
          <div className="flex flex-wrap gap-2">
            {PERFORMANCE_RATINGS.map((r) => (
              <button
                key={r.value}
                type="button"
                className="btn btn-outline btn-sm"
                disabled={disabled}
                onClick={() => onRate(r.value)}
              >
                {r.label}
              </button>
            ))}
          </div>
          <p className="text-caption text-base-content/70">
            Guru keeps your word for it, but it doesn't count as shown.
          </p>
        </div>
      )}
    </div>
  );
}
