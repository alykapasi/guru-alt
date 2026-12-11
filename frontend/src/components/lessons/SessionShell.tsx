import { LazyOutlet } from "../layout/LazyOutlet";
import { ImpersonationBanner } from "../ImpersonationBanner";
import { SkipLink } from "../layout/SkipLink";

/** A guided-practice session in focus mode: no rail and no tools, only the lesson. The session
 * page draws its own bar (`FocusBar`), because only it knows the subject to return to. */
export function SessionShell() {
  return (
    <div className="bg-base-100 flex h-svh flex-col">
      <SkipLink />
      <ImpersonationBanner />
      <div className="flex min-h-0 flex-1 flex-col">
        <LazyOutlet />
      </div>
    </div>
  );
}
