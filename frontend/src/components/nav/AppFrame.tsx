import { useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { Menu } from "lucide-react";
import { ImpersonationBanner } from "../ImpersonationBanner";
import { Mark } from "../Logo";
import { SkipLink } from "../layout/SkipLink";
import { SidePanel } from "../layout/SidePanel";
import { useMediaQuery, WIDE_QUERY } from "../../hooks/useMediaQuery";
import { HOME } from "../../lib/home";
import { Rail, RailContents } from "./Rail";

/** Every signed-in page except a lesson in focus mode: the rail on the left when wide; below
 * the breakpoint a slim bar whose menu opens the rail's contents as a modal sheet (S53).
 *
 * `fill` pins the frame to the viewport for the two-pane routes (chat) that scroll inside
 * themselves; without it the page scrolls and the rail stays put. */
export function AppFrame({ fill = false, children }: { fill?: boolean; children: ReactNode }) {
  const wide = useMediaQuery(WIDE_QUERY);
  const { pathname, search } = useLocation();
  const here = pathname + search;
  // Keyed on where it was opened: choosing anything in it is a navigation, and the sheet has
  // done its job — no effect needed to close it.
  const [menu, setMenu] = useState<{ open: boolean; at: string }>({ open: false, at: here });
  const menuOpen = menu.open && menu.at === here;
  const close = () => setMenu({ open: false, at: here });

  return (
    <div className={`bg-base-200 flex flex-col ${fill ? "h-svh" : "min-h-svh"}`}>
      <SkipLink />
      {/* Above everything rather than inside the content: an administrator who has forgotten
          whose account they are reading will not notice a notice that scrolls away (P10). */}
      <ImpersonationBanner />
      <div className="flex min-h-0 flex-1">
        {wide && <Rail />}
        <div className="flex min-w-0 flex-1 flex-col">
          {!wide && (
            <header className="bg-base-200 border-base-300 flex h-14 shrink-0 items-center justify-between border-b px-3">
              <Link to={HOME} aria-label="Guru, today">
                <Mark size={34} />
              </Link>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => setMenu({ open: true, at: here })}
              >
                <Menu size={18} aria-hidden />
                Menu
              </button>
            </header>
          )}
          {!wide && (
            <SidePanel open={menuOpen} onClose={close} side="left" label="Menu" width="w-72">
              <nav aria-label="Main" className="bg-base-200 flex min-h-0 flex-1 flex-col">
                <RailContents layout="sheet" onNavigate={close} />
              </nav>
            </SidePanel>
          )}
          {children}
        </div>
      </div>
    </div>
  );
}
