import React from "react";
import ReactDOM from "react-dom/client";
import { HashRouter, Navigate, Route, Routes } from "react-router-dom";

import App from "./App";
import Login from "./pages/Login";
import Meetings from "./pages/Meetings";
import MeetingDetail from "./pages/MeetingDetail";
import Admin from "./pages/Admin";
import { initTheme } from "./lib/theme";
import "./index.css";

/** Register the service worker, which exists only so the app can be installed.
 *
 *  An installed app gets its own task on Android rather than being a tab the
 *  browser may freeze, which is the best chance a web page has of still
 *  recording when the phone is on something else. It caches nothing - see
 *  public/sw.js. Localhost over plain HTTP counts as secure, so this also
 *  works in development. */
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      // Not fatal: the app runs fine uninstalled.
    });
  });
}

initTheme();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {/* Opt in to the v7 behaviours now; silences the upgrade warnings and
        nothing here depends on the old semantics. */}
    <HashRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/" element={<App />}>
          <Route index element={<Navigate to="/meetings" replace />} />
          <Route path="meetings" element={<Meetings />} />
          <Route path="meetings/:id" element={<MeetingDetail />} />
          <Route path="admin" element={<Admin />} />
        </Route>
      </Routes>
    </HashRouter>
  </React.StrictMode>,
);
