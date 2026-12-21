import { LazyOutlet } from "./layout/LazyOutlet";
import { AppFrame } from "./nav/AppFrame";

/** Layout for the ordinary pages under /app: the rail, and the page on the desk. */
export function PageShell() {
  return (
    <AppFrame>
      <main
        id="main"
        tabIndex={-1}
        className="mx-auto w-full max-w-[1120px] flex-1 px-4 py-8 outline-none sm:px-8 lg:py-12"
      >
        <LazyOutlet />
      </main>
    </AppFrame>
  );
}
