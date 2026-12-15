import type { FlagCode } from "../api/types";
import { FLAG_MEANINGS, FLAG_TITLES } from "../lib/flags";
import { STATUS_HELP } from "../lib/status";
import { useLetterShortcuts } from "../lib/shortcuts";
import { Dialog } from "./Dialog";

function statusItem({ status, meaning }: (typeof STATUS_HELP)[number]) {
  return (
    <li key={status.text}>
      {status.symbol} {status.text.replace(/…$/, "")}: {meaning}
    </li>
  );
}

/** Spec §7.4: the shortcuts, statuses and flag titles on one short page. The letter shortcuts
 * are listed only while they are on (CGL-173). */
export function HelpDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const letters = useLetterShortcuts().on;
  return (
    <Dialog open={open} label="Help" onClose={onClose} className="dialog help">
      <h2>Help</h2>
      <h3>Keyboard shortcuts</h3>
      <dl className="shortcuts">
        {letters ? (
          <>
            <dt>
              <kbd>n</kbd>
            </dt>
            <dd>Next passage to check</dd>
            <dt>
              <kbd>p</kbd>
            </dt>
            <dd>Previous passage to check</dd>
          </>
        ) : null}
        <dt>
          <kbd>Enter</kbd>
        </dt>
        <dd>Open or close the selected passage</dd>
        <dt>
          <kbd>Esc</kbd>
        </dt>
        <dd>Close the passage, a menu or this window</dd>
        {letters ? (
          <>
            <dt>
              <kbd>?</kbd>
            </dt>
            <dd>Open this help</dd>
          </>
        ) : null}
      </dl>
      <p className="muted">
        {letters
          ? "You can turn off the letter shortcuts (n, p and ?) in Settings."
          : "The letter shortcuts (n, p and ?) are turned off. To turn them back on, go to Settings."}
      </p>
      <h3>What the statuses mean</h3>
      <ul>
        {STATUS_HELP.slice(0, 1).map(statusItem)}
        <li>
          <span role="group" aria-label="Example">
            ⚠ 3 to check
          </span>
          : passages worth a look before you download. The number is only an example.
        </li>
        {STATUS_HELP.slice(1).map(statusItem)}
      </ul>
      <h3>Why a passage is marked</h3>
      <ul>
        {(Object.keys(FLAG_TITLES) as FlagCode[]).map((code) => (
          <li key={code}>
            <strong>{FLAG_TITLES[code]}</strong>: {FLAG_MEANINGS[code]}
          </li>
        ))}
      </ul>
      <div className="row end">
        <button type="button" className="primary" onClick={onClose}>
          Close
        </button>
      </div>
    </Dialog>
  );
}
