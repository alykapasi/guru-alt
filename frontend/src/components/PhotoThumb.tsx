import { Image as ImageIcon } from "lucide-react";
import { usePhotoUrl } from "../api/photos";

export function PhotoThumb({ path, alt }: { path: string; alt: string }) {
  const url = usePhotoUrl(path);
  return (
    <span className="bg-base-200 border-base-300 rounded-field flex size-20 items-center justify-center overflow-hidden border">
      {url ? (
        <img src={url} alt={alt} className="size-full object-cover" />
      ) : (
        <ImageIcon size={20} className="text-base-content/70" aria-label={alt} role="img" />
      )}
    </span>
  );
}
