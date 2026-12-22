import type { SpanDetail } from "../api/types";

type Origin = NonNullable<SpanDetail["carried_from"]>;

/** CGL-244: where a passage kept from an earlier version of the file comes from. Its scores and a
 * person's latest check can come from different versions, so the note says each on its own. Who
 * checked it is for administrators, so it isn't sent here. */
export function CarriedNote({ origin }: { origin: Origin }) {
  return (
    <p className="muted" role="note">
      Carried over from version {origin.from_version}
      {origin.checked_version === origin.from_version ? (
        <>, where a person checked it. </>
      ) : (
        <>. A person last checked it in version {origin.checked_version}. </>
      )}
      Its scores are from version {origin.origin_version}
      {origin.scored_before_edit ? ", before its text was changed" : ""}.
    </p>
  );
}
