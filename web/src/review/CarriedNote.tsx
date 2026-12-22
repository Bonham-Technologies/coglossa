import type { SpanDetail } from "../api/types";

type Origin = NonNullable<SpanDetail["carried_from"]>;

/** CGL-244: where a passage kept from an earlier version of the file comes from. Its scores and a
 * person's latest check can come from different versions, so the note says each on its own. */
export function CarriedNote({ origin }: { origin: Origin }) {
  const name = origin.checked_by;
  const who = (nobody: string) => (name ? <span dir="auto">{name}</span> : nobody);
  return (
    <p className="muted" role="note">
      Carried over from version {origin.from_version}
      {origin.checked_version === origin.from_version ? (
        <>, where {who("a person")} checked it. </>
      ) : (
        <>
          . {who("A person")} last checked it in version {origin.checked_version}.{" "}
        </>
      )}
      Its scores are from version {origin.origin_version}
      {origin.scored_before_edit ? ", before its text was changed" : ""}.
    </p>
  );
}
