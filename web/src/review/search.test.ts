import { fold, isSearch, marked, MAX_SEARCH, searchFrom } from "./search";

const marks = (text: string, query: string) =>
  marked(text, query)
    .filter((p) => p.mark)
    .map((p) => p.text);

describe("fold (CGL-151: as the server folds)", () => {
  it("drops case, accents and compatibility forms", () => {
    expect(fold("ÉCOLE ﬁnie")).toBe("ecole finie");
    expect(fold("ὉΔΌΣ Жук")).toBe("οδοσ жук"); // final sigma as any other
  });

  it("keeps the vowel signs of other scripts", () => {
    expect(fold("किताब")).toBe("किताब");
  });
});

describe("isSearch", () => {
  it.each(["", "   ", "́", " ́ ̈ "])("%j has nothing to find", (q) => {
    expect(isSearch(q)).toBe(false);
  });

  it("finds anything else", () => {
    expect(isSearch(" é ")).toBe(true);
  });
});

describe("marked", () => {
  it("marks every match in the original's own letters", () => {
    expect(marks("L'École et l'ECOLE", "ecole")).toEqual(["École", "ECOLE"]);
    expect(marks("La ﬁn", "fin")).toEqual(["ﬁn"]);
    expect(marks("Ὁδός", "οδος")).toEqual(["Ὁδός"]);
  });

  it("marks a match across the sentences of a passage", () => {
    expect(marks("Le chat dort. Il pleut.", "DORT. IL")).toEqual(["dort. Il"]);
  });

  it("keeps the text whole", () => {
    const pieces = marked("Un café, deux cafés", " CAFE ");
    expect(pieces.map((p) => p.text).join("")).toBe("Un café, deux cafés");
    expect(pieces.filter((p) => p.mark).map((p) => p.text)).toEqual(["café", "café"]);
  });

  it("marks nothing without a search or a match", () => {
    expect(marked("Fin.", "́")).toEqual([{ text: "Fin.", mark: false }]);
    expect(marked("Fin.", "début")).toEqual([{ text: "Fin.", mark: false }]);
    expect(marked("", "x")).toEqual([]);
  });

  it("marks letters outside the basic plane whole", () => {
    expect(marks("a 𝐀b c", "𝐀b")).toEqual(["𝐀b"]);
  });
});

describe("searchFrom", () => {
  it("reads the search from the address, at most 200 characters", () => {
    expect(searchFrom(new URLSearchParams("q=caf%C3%A9"))).toBe("café");
    expect(searchFrom(new URLSearchParams(""))).toBe("");
    expect(searchFrom(new URLSearchParams(`q=${"x".repeat(250)}`))).toHaveLength(MAX_SEARCH);
  });
});
