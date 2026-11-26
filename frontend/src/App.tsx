import { useEffect, useState } from "react";
import { Link, NavLink, Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";

import {
  IconChevronLeft,
  IconClose,
  IconMeetings,
  IconMenu,
  IconMoon,
  IconSignOut,
  IconPause,
  IconPlay,
  IconSliders,
  IconStop,
  IconSun,
} from "./components/icons";
import { api, token, type User } from "./lib/api";
import { CompanyLogo } from "./components/CompanyLogo";
import { formatElapsed, RecorderProvider, useRecorder } from "./lib/recorder";
import { useTheme } from "./lib/theme";

/** Shown on every page while a recording runs or saves, so Stop is never out of reach. */
function RecordingBar() {
  const r = useRecorder();
  const location = useLocation();
  if (r.status === "idle" && !r.canRetryUpload) return null;

  const onMeetingPage = r.meetingId && location.pathname === `/meetings/${r.meetingId}`;
  return (
    <div className={`recording-bar ${r.status === "idle" ? "is-error" : ""}`} role="status" aria-live="polite">
      {r.status === "idle" ? (
        <>
          <span className="grow">{r.error || "The recording could not be uploaded."}</span>
          <button className="btn btn-sm btn-primary" onClick={r.retryUpload}>
            Retry upload
          </button>
        </>
      ) : (
        <>
          <span className={`live-dot ${r.status === "paused" ? "paused" : ""}`} aria-hidden="true" />
          <span className="recording-bar-text grow">
            <strong>
              {r.status === "starting"
                ? "Starting recording…"
                : r.status === "saving"
                  ? "Saving the recording…"
                  : r.status === "paused"
                    ? `Paused at ${formatElapsed(r.seconds)}`
                    : `Recording ${formatElapsed(r.seconds)}`}
            </strong>
            {r.title && <span className="dim"> · {r.title}</span>}
            {/* The clock time this started, so anyone reading along knows when
                the meeting actually happened, not just how long it has run. */}
            {r.startedAt && (r.status === "recording" || r.status === "paused") && (
              <span className="dim">
                {" "}
                · since{" "}
                {new Date(r.startedAt).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}
              </span>
            )}
            {r.status === "recording" && r.liveOn && <span className="dim"> · live transcript on</span>}
            {/* The phone muted the microphone while this page was behind
                something else. Said now, while the meeting can still be
                salvaged, rather than discovered in the transcript later. */}
            {/* Measured from the microphone itself, so it catches a muted
                mic or a dropped headset as well as a backgrounded page. */}
            {r.inputSilent && r.status === "recording" && (
              <span className="hidden-warn"> · no sound reaching the microphone</span>
            )}
            {r.wasHidden && !r.inputSilent && (
              <span className="hidden-warn">
                {" "}
                · the screen was locked — that part is silent
              </span>
            )}
          </span>
          {r.meetingId && !onMeetingPage && (r.status === "recording" || r.status === "paused") && (
            <Link className="small" to={`/meetings/${r.meetingId}`}>
              View live transcript
            </Link>
          )}
          {(r.status === "recording" || r.status === "paused") && (
            <>
              {r.status === "recording" ? (
                <button className="btn btn-sm" onClick={r.pause}>
                  <IconPause size={14} />
                  Pause
                </button>
              ) : (
                <button className="btn btn-sm btn-primary" onClick={r.resume}>
                  <IconPlay size={14} />
                  Resume
                </button>
              )}
              <button className="btn btn-sm btn-rec" onClick={r.stop}>
                <IconStop size={14} />
                Stop
              </button>
            </>
          )}
        </>
      )}
    </div>
  );
}

function initials(name: string) {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");
}

/** The app's mark and name, and the way back to the meetings list.
 *
 *  A logo in the corner is the one thing everybody already expects to be a way
 *  home, so it is a link rather than decoration. `onNavigate` closes the drawer
 *  on a phone, where the sidebar copy of this is what you can actually reach. */
function Brand({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <Link className="brand" to="/meetings" onClick={onNavigate} title="Go to meetings">
      {/* The same mark as the favicon and the home-screen icon. */}
      <img className="mark" src="/favicon.svg" alt="" width={30} height={30} />
      <span className="name">
        Neo <b>Minutes</b>
      </span>
    </Link>
  );
}

const COLLAPSED_KEY = "nm.sidebar.collapsed";

function readCollapsed() {
  try {
    return localStorage.getItem(COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [navOpen, setNavOpen] = useState(false);
  // Desktop only: the sidebar shrinks to an icon rail. Phones use the drawer.
  const [collapsed, setCollapsed] = useState(readCollapsed);

  function toggleCollapsed() {
    setCollapsed((c) => {
      try {
        localStorage.setItem(COLLAPSED_KEY, c ? "0" : "1");
      } catch {
        // Private mode: the choice just is not remembered.
      }
      return !c;
    });
  }
  const { resolved, cycle } = useTheme();
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    if (!token.get()) {
      setLoading(false);
      return;
    }
    api
      .me()
      .then(setUser)
      .catch(() => token.clear())
      .finally(() => setLoading(false));
  }, []);

  // Close the drawer on navigation, or it stays open over the new page.
  useEffect(() => {
    setNavOpen(false);
  }, [location.pathname]);

  // Lock the page behind the drawer. Without this the content scrolls under the
  // finger on a phone while the drawer sits still, which feels broken.
  useEffect(() => {
    document.body.classList.toggle("nav-open", navOpen);
    return () => document.body.classList.remove("nav-open");
  }, [navOpen]);

  if (loading) {
    return (
      <div className="auth">
        <p className="dim">Loading…</p>
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;

  function signOut() {
    token.clear();
    navigate("/login");
  }

  const themeLabel = resolved === "dark" ? "Switch to light theme" : "Switch to dark theme";

  return (
    <RecorderProvider>
    <div className={`shell ${collapsed ? "is-collapsed" : ""}`}>
      {navOpen && (
        <button className="scrim" aria-label="Close menu" onClick={() => setNavOpen(false)} />
      )}

      <aside className="sidebar" data-open={navOpen}>
        <div className="sidebar-head">
          <Brand onNavigate={() => setNavOpen(false)} />
          <button
            className="collapse-btn"
            onClick={toggleCollapsed}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <IconChevronLeft size={16} />
          </button>
        </div>

        <nav className="sidebar-nav">
          <span className="nav-section">Workspace</span>
          <NavLink to="/meetings" className="nav-item" title="Meetings">
            <IconMeetings />
            <span className="nav-label">Meetings</span>
          </NavLink>
          {user.role === "admin" && (
            <NavLink to="/admin" className="nav-item" title="Settings">
              <IconSliders />
              <span className="nav-label">Settings</span>
            </NavLink>
          )}
        </nav>

        <div className="sidebar-foot">
          <div className="who-row" title={`${user.full_name} · ${user.email}`}>
            <span className="avatar">{initials(user.full_name)}</span>
            <span className="who">
              <strong>{user.full_name}</strong>
              <span>{user.email}</span>
            </span>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <button
              className="btn btn-ghost btn-sm grow side-btn"
              onClick={cycle}
              title={themeLabel}
              aria-label={themeLabel}
            >
              {resolved === "dark" ? <IconSun size={15} /> : <IconMoon size={15} />}
              <span className="nav-label">{resolved === "dark" ? "Light" : "Dark"}</span>
            </button>
            <button className="btn btn-ghost btn-sm grow side-btn" onClick={signOut} title="Sign out" aria-label="Sign out">
              <IconSignOut size={15} />
              <span className="nav-label">Sign out</span>
            </button>
          </div>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <button
            className="btn btn-ghost btn-icon"
            onClick={() => setNavOpen((open) => !open)}
            aria-label={navOpen ? "Close menu" : "Open menu"}
            aria-expanded={navOpen}
          >
            {navOpen ? <IconClose /> : <IconMenu />}
          </button>
          <Brand />
          <button
            className="btn btn-ghost btn-icon"
            style={{ marginLeft: "auto" }}
            onClick={cycle}
            aria-label={themeLabel}
          >
            {resolved === "dark" ? <IconSun /> : <IconMoon />}
          </button>
        </header>

        <RecordingBar />
        <main className="content">
          <Outlet context={{ user }} />
        </main>
        {/* Outside <main>, so it is the last thing in the column and the
            content above it takes the slack: on a short page the logo sits on
            the bottom edge rather than floating under the last card. */}
        <CompanyLogo className="on-phone company-foot" />
      </div>
    </div>
    </RecorderProvider>
  );
}
