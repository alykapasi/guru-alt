import { useRef, useState, type ComponentType } from "react";
import { Link, NavLink, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  Brain,
  Gauge,
  Library,
  LogOut,
  Map,
  MessageCircle,
  NotebookPen,
  Plus,
  Sunrise,
  UserRound,
} from "lucide-react";
import { Mark } from "../Logo";
import { ThemeToggle } from "../ThemeToggle";
import { Ring } from "./Ring";
import { useCurrentLearner } from "../../api/auth";
import { useSubjectMastery, useSubjects } from "../../api/hooks";
import type { components } from "../../api/schema";
import { ClerkUserButton } from "../../auth/ClerkPanels";
import { clerkEnabled } from "../../auth/mode";
import { useSignOutEverywhere } from "../../auth/session";
import { initials, masteredShare } from "../../lib/mastery";
import { HOME } from "../../lib/home";

type Subject = components["schemas"]["SubjectRead"];
type Icon = ComponentType<{ size?: number; strokeWidth?: number; "aria-hidden"?: boolean }>;

/** The tools beside learning, after the learner's own subjects. */
const TOOLS = [
  { to: "/app/chat", label: "Chat", icon: MessageCircle },
  { to: "/app/uploads", label: "Library", icon: Library },
  { to: "/app/notes", label: "Notes", icon: NotebookPen },
  { to: "/app/dashboard", label: "Progress", icon: Map },
];

/** About the learner rather than their learning — under their avatar. */
const ACCOUNT_LINKS = [
  { to: "/app/memory", label: "Memory", icon: Brain },
  { to: "/app/account", label: "Account", icon: UserRound },
];

/** Offered only to an administrator (P10). Not a security decision — the API refuses a
 * non-administrator whatever is rendered — but a link that answers 403 teaches people the
 * product is broken. */
const ADMIN_LINK = { to: "/app/admin", label: "Admin", icon: Gauge };

export type RailLayout = "rail" | "sheet";

/** One place to go. In the rail an icon over a short label; in the narrow sheet a row. */
function itemClass(layout: RailLayout, active: boolean) {
  const shape =
    layout === "rail"
      ? "w-[4.25rem] flex-col gap-1 py-2 text-[0.75rem] leading-4 font-semibold text-center"
      : "w-full gap-3 px-3 py-2.5 text-body";
  const state = active
    ? layout === "rail"
      ? "bg-base-100 text-base-content shadow-sheet"
      : "bg-primary/10 text-primary"
    : "text-base-content/70 hover:bg-base-100/60 hover:text-base-content";
  return `flex items-center rounded-field transition-colors ${shape} ${state}`;
}

function SubjectLink({
  subject,
  layout,
  active,
  onNavigate,
}: {
  subject: Subject;
  layout: RailLayout;
  active: boolean;
  onNavigate?: () => void;
}) {
  const { data } = useSubjectMastery(subject.id);
  const share = data ? masteredShare(data.topics) : 0;
  const started = (data?.assessed_kcs ?? 0) > 0;
  return (
    <Link
      to={`/app/lessons?subject=${subject.id}`}
      aria-current={active ? "page" : undefined}
      title={subject.name}
      onClick={onNavigate}
      className={itemClass(layout, active)}
    >
      <Ring share={share} size={layout === "rail" ? 40 : 34} dashed={!started}>
        {initials(subject.name)}
      </Ring>
      <span className={layout === "rail" ? "w-full truncate px-1.5" : "truncate"}>
        {subject.name}
      </span>
    </Link>
  );
}

function ToolLink({
  to,
  label,
  icon: Icon,
  layout,
  onNavigate,
}: {
  to: string;
  label: string;
  icon: Icon;
  layout: RailLayout;
  onNavigate?: () => void;
}) {
  return (
    <NavLink to={to} onClick={onNavigate} className={({ isActive }) => itemClass(layout, isActive)}>
      <Icon size={20} strokeWidth={1.75} aria-hidden />
      {label}
    </NavLink>
  );
}

/** The account at the foot of the rail: memory, account settings, the admin portal and
 * signing out, in a disclosure that opens from the keyboard with no script of ours. */
function AccountMenu({ layout, onNavigate }: { layout: RailLayout; onNavigate?: () => void }) {
  const navigate = useNavigate();
  const { data: learner } = useCurrentLearner();
  const signOutEverywhere = useSignOutEverywhere();
  const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLDetailsElement>(null);
  const links = [...ACCOUNT_LINKS, ...(learner?.is_admin ? [ADMIN_LINK] : [])];
  const name = learner ? learner.display_name || learner.handle : "Account";
  const close = () => {
    ref.current?.removeAttribute("open");
    onNavigate?.();
  };

  async function signOut() {
    setBusy(true);
    try {
      await signOutEverywhere();
      navigate("/signin", { replace: true });
    } finally {
      setBusy(false);
    }
  }

  const row =
    "text-base-content/70 hover:bg-base-200 hover:text-base-content rounded-field flex items-center gap-2 px-3 py-2 text-caption";
  return (
    <details
      ref={ref}
      aria-label="Account menu"
      className={
        layout === "rail" ? "dropdown dropdown-right dropdown-end" : "dropdown dropdown-top"
      }
    >
      <summary
        className={`${itemClass(layout, false)} cursor-pointer list-none`}
        title={layout === "rail" ? name : undefined}
      >
        <span className="bg-primary/10 text-primary grid size-9 place-items-center rounded-full text-[0.875rem] font-bold">
          {name.slice(0, 1).toUpperCase()}
        </span>
        <span className={layout === "rail" ? "sr-only" : "truncate"}>{name}</span>
      </summary>
      <ul className="dropdown-content menu bg-base-100 rounded-box border-base-300 shadow-sheet z-50 mx-2 w-56 border p-2">
        <li className="text-caption text-base-content/70 truncate px-3 py-1.5">{name}</li>
        {links.map(({ to, label, icon: Icon }) => (
          <li key={to}>
            <NavLink to={to} className={row} onClick={close}>
              <Icon size={16} aria-hidden />
              {label}
            </NavLink>
          </li>
        ))}
        {/* Clerk's own menu carries sign-out and account management together, so Guru's
            button would offer the same action twice. `ClerkSessionWatcher` ends Guru's
            session when Clerk's ends (S21). */}
        {!clerkEnabled && (
          <li>
            <button type="button" onClick={signOut} disabled={busy} className={row}>
              <LogOut size={16} aria-hidden />
              Sign out
            </button>
          </li>
        )}
      </ul>
    </details>
  );
}

/** Everything the rail holds, laid out as the rail itself (wide screens) or as rows in the
 * narrow menu sheet. Today, then the learner's own subjects as mastery rings, then the tools,
 * then the account (docs/DESIGN.md "Layout"). */
export function RailContents({
  layout,
  onNavigate,
}: {
  layout: RailLayout;
  onNavigate?: () => void;
}) {
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  const { data: subjects } = useSubjects();
  const onLessons = pathname === HOME;
  const chosen = onLessons ? params.get("subject") : null;
  const rail = layout === "rail";
  const group = rail ? "flex flex-col items-center gap-1" : "flex flex-col gap-1";
  const rule = rail ? "border-base-300 mx-auto w-10 border-t" : "border-base-300 border-t";

  return (
    <div className={`flex min-h-0 flex-1 flex-col gap-3 ${rail ? "items-center py-4" : "p-3"}`}>
      {rail && (
        <Link
          to={HOME}
          aria-label="Guru, today"
          className="mb-2 rounded-[13px]"
          onClick={onNavigate}
        >
          <Mark size={44} />
        </Link>
      )}
      <div className={group}>
        <Link
          to={HOME}
          aria-current={onLessons && !chosen ? "page" : undefined}
          onClick={onNavigate}
          className={itemClass(layout, onLessons && !chosen)}
        >
          <Sunrise size={20} strokeWidth={1.75} aria-hidden />
          Today
        </Link>
      </div>
      <div className={rule} />
      <ul
        aria-label="Your subjects"
        className={`${group} min-h-0 flex-1 overflow-y-auto ${rail ? "w-full" : ""}`}
      >
        {subjects?.map((s) => (
          <li key={s.id} className={rail ? "flex justify-center" : undefined}>
            <SubjectLink
              subject={s}
              layout={layout}
              active={chosen === s.id}
              onNavigate={onNavigate}
            />
          </li>
        ))}
        <li className={rail ? "flex justify-center" : undefined}>
          <NavLink
            to="/app/subjects/new"
            onClick={onNavigate}
            className={({ isActive }) => itemClass(layout, isActive)}
          >
            <span className="border-base-content/30 grid size-9 place-items-center rounded-full border-[1.5px] border-dashed">
              <Plus size={18} aria-hidden />
            </span>
            New subject
          </NavLink>
        </li>
      </ul>
      <div className={rule} />
      <div role="group" aria-label="Tools" className={group}>
        {TOOLS.map((t) => (
          <ToolLink key={t.to} {...t} layout={layout} onNavigate={onNavigate} />
        ))}
      </div>
      <div className={`${group} ${rail ? "" : "border-base-300 border-t pt-3"}`}>
        <ThemeToggle />
        <AccountMenu layout={layout} onNavigate={onNavigate} />
        {clerkEnabled && <ClerkUserButton />}
      </div>
    </div>
  );
}

/** The rail on a wide screen: always there, sticky, on the desk colour. */
export function Rail() {
  return (
    <nav
      aria-label="Main"
      className="bg-base-200 border-base-300 sticky top-0 flex h-svh w-[5.25rem] shrink-0 flex-col border-r"
    >
      <RailContents layout="rail" />
    </nav>
  );
}
