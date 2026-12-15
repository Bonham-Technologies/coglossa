import { createContext, useContext, useEffect } from "react";

/** The id of the frame's main area, where the skip link lands when no translation is shown. */
export const MAIN_ID = "main-content";

/** The current passage row of the translation on the page: the table's one Tab stop. */
const CURRENT_ROW = 'table.document tbody tr[tabindex="0"]';

const TranslationShown = createContext<(shown: boolean) => void>(() => {});

export const TranslationShownProvider = TranslationShown.Provider;

/** Tell the frame a translation's passages are on the page while `shown`, so the skip link
 * offers to go straight to them. */
export function useTranslationShown(shown: boolean): void {
  const setShown = useContext(TranslationShown);
  useEffect(() => {
    setShown(shown);
    return () => setShown(false);
  }, [shown, setShown]);
}

/** CGL-177 (WCAG 2.4.1): the page's first Tab stop, hidden until focused. It passes the top bar
 * and the sidebar: to the translation's current passage when one is shown, otherwise to the
 * main area, so the next Tab goes on into the page. */
export function SkipLink({ toTranslation }: { toTranslation: boolean }) {
  return (
    <a
      href={`#${MAIN_ID}`}
      className="skip-link"
      onClick={(event) => {
        event.preventDefault(); // the address keeps no #fragment
        const row = document.querySelector<HTMLElement>(CURRENT_ROW);
        if (row) {
          row.focus();
          return;
        }
        const main = document.getElementById(MAIN_ID);
        if (!main) return;
        // Focusable for this jump only: a main area that stayed focusable would take focus from
        // every click on its text, where the passage panel and the menus expect none.
        main.tabIndex = -1;
        main.addEventListener("blur", () => main.removeAttribute("tabindex"), { once: true });
        main.focus();
      }}
    >
      {toTranslation ? "Skip to the translation" : "Skip to the main content"}
    </a>
  );
}
