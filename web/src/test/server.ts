import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { me } from "./fixtures";

// Every page renders the frame: it asks who is signed in and lists the sets.
export const server = setupServer(
  http.get("*/api/me", () => HttpResponse.json(me)),
  http.get("*/api/projects", () => HttpResponse.json([])),
  // Technical details (CGL-149): a set's quality scorecard, empty unless a test serves one
  http.get("*/api/projects/:projectId/scorecard", ({ params }) =>
    HttpResponse.json({ project_id: params.projectId, languages: [] }),
  ),
  // CGL-287: a set has no past translations unless a test serves some
  http.get("*/api/projects/:projectId/memory/found", () =>
    HttpResponse.json({ units: 0, count: 0, pairs: [] }),
  ),
);
