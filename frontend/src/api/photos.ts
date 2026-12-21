import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiFetch } from "./client";
import type { components } from "./schema";

/** Photos sent as answers to a hands-on task (W8). */
export type AttemptPhoto = components["schemas"]["AttemptPhotoRead"];

/** Most photos one attempt takes — MAX_PHOTOS in app/learning/photo_grading.py. */
export const MAX_PHOTOS = 3;

/** What the server can read. Asking for these makes an iPhone convert its own format. */
export const PHOTO_TYPES = "image/jpeg,image/png,image/webp";

const KEY = ["attempt-photos"];

/** Every photo the learner has sent and not deleted, newest first. */
export function useAttemptPhotos() {
  return useQuery({
    queryKey: KEY,
    queryFn: async () => {
      const { data, error } = await api.GET("/api/v1/attempt-photos");
      if (error) throw error;
      return data;
    },
  });
}

export function useAddPhoto(itemId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (file: File): Promise<AttemptPhoto> => {
      const form = new FormData();
      form.append("file", file);
      const res = await apiFetch(`/api/v1/items/${itemId}/photos`, { method: "POST", body: form });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
        // The server's refusals are written for the learner; anything else is not.
        throw new Error(
          typeof body?.detail === "string" ? body.detail : "That photo couldn't be added.",
        );
      }
      return res.json();
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
}

export function useDeletePhoto() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (photoId: string) => {
      const { error } = await api.DELETE("/api/v1/attempt-photos/{photo_id}", {
        params: { path: { photo_id: photoId } },
      });
      if (error) throw error;
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
}

/** The picture as a local URL. Fetched rather than linked, so it carries the same credentials
 * as every other request, an administrator's visit included. */
export function usePhotoUrl(path: string): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let made: string | null = null;
    let gone = false;
    void apiFetch(path)
      .then((res) => (res.ok ? res.blob() : null))
      .then((blob) => {
        if (!blob || gone) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => {});
    return () => {
      gone = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [path]);
  return url;
}
