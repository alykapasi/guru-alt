import { LazyOutlet } from "../layout/LazyOutlet";
import { AppFrame } from "../nav/AppFrame";

/** Full-height layout for a guided-practice session — like ChatShell, breaks out of PageShell's
 * centered column so the transcript + item side panel can use the full viewport, but with no
 * conversation sidebar (a session is a single focused run, not something to switch between). */
export function SessionShell() {
  return (
    <AppFrame fill>
      <div className="flex min-h-0 flex-1">
        <LazyOutlet />
      </div>
    </AppFrame>
  );
}
