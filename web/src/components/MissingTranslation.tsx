import { Link } from "react-router";
import { ApiError } from "../api/client";

/** True when the server said the set or run does not exist (or is not the caller's to see). */
export function isMissing(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}

/** What a deleted or foreign translation's address shows: plain words and a way on. */
export function MissingTranslation() {
  return (
    <section>
      <h1>This translation isn&apos;t here</h1>
      <p>It may have been deleted, or it belongs to another team.</p>
      <p>
        <Link to="/" className="button primary">
          New translation
        </Link>
      </p>
    </section>
  );
}
