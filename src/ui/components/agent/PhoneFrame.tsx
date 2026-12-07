"use client";

import { useEffect, useState, type ReactNode } from "react";

function formatClock(date: Date): string {
  return date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: false });
}

/** The device clock, set after mount so server and client render the same markup. */
function useClock(): string {
  const [time, setTime] = useState("");

  useEffect(() => {
    const tick = () => setTime(formatClock(new Date()));
    tick();
    const timer = window.setInterval(tick, 15_000);
    return () => window.clearInterval(timer);
  }, []);

  return time;
}

function StatusIcons() {
  return (
    <span className="phone-status-icons">
      {/* Cellular signal */}
      <svg viewBox="0 0 18 12" fill="currentColor">
        <rect x="0" y="8" width="3" height="4" rx="1" />
        <rect x="5" y="5.5" width="3" height="6.5" rx="1" />
        <rect x="10" y="3" width="3" height="9" rx="1" />
        <rect x="15" y="0" width="3" height="12" rx="1" />
      </svg>
      {/* Wi-Fi */}
      <svg viewBox="0 0 16 12" fill="currentColor">
        <path d="M8 2.2c2.4 0 4.6.9 6.3 2.5l1.2-1.3A10.8 10.8 0 0 0 8 .4 10.8 10.8 0 0 0 .5 3.4l1.2 1.3A9 9 0 0 1 8 2.2Z" />
        <path d="M8 5.6c1.5 0 2.8.5 3.8 1.5l1.2-1.3A7.3 7.3 0 0 0 8 3.8a7.3 7.3 0 0 0-5 2l1.2 1.3c1-1 2.3-1.5 3.8-1.5Z" />
        <path d="M8 9a2 2 0 0 1 1.4.6L8 11.2 6.6 9.6A2 2 0 0 1 8 9Z" />
      </svg>
      {/* Battery */}
      <svg viewBox="0 0 26 12" fill="none">
        <rect x="0.5" y="0.5" width="22" height="11" rx="3" stroke="currentColor" opacity="0.5" />
        <rect x="2.5" y="2.5" width="15" height="7" rx="1.5" fill="currentColor" />
        <rect x="24" y="4" width="1.5" height="4" rx="0.75" fill="currentColor" opacity="0.5" />
      </svg>
    </span>
  );
}

/**
 * A generic smartphone, with no brand, that hosts the client agent as an app: a
 * status bar with a punch-hole camera, the app's screen, and a home indicator.
 */
export function PhoneFrame({ children }: { children: ReactNode }) {
  const time = useClock();

  return (
    <div className="phone-stage">
      <div className="phone-device">
        <div className="phone-screen">
          <div className="phone-status-bar" aria-hidden="true">
            <span className="phone-clock">{time}</span>
            <span className="phone-camera" />
            <StatusIcons />
          </div>
          <div className="phone-app">{children}</div>
          <div className="phone-home-indicator" aria-hidden="true" />
        </div>
      </div>
    </div>
  );
}

/** The title bar of an app running on the phone, with optional actions on the right. */
export function PhoneAppBar({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle?: string;
  children?: ReactNode;
}) {
  return (
    <div className="phone-app-bar">
      <span className="phone-app-mark" aria-hidden="true">
        {title.charAt(0)}
      </span>
      <span className="phone-app-title">
        <strong>{title}</strong>
        {subtitle && <small>{subtitle}</small>}
      </span>
      {children && <div className="phone-app-actions">{children}</div>}
    </div>
  );
}
