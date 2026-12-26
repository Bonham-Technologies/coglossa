import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import {
  ACCEPTED,
  CHECK_ACCEPTED,
  CHECK_KINDS,
  DropArea,
  FILE_KINDS,
  fileKinds,
  fileProblem,
  sizeText,
  TWO_FILES_ACCEPTED,
  TWO_FILES_KINDS,
} from "./DropArea";

function Harness({ maxMb = 4, active = true }: { maxMb?: number | null; active?: boolean }) {
  const [files, setFiles] = useState<File[]>([]);
  return <DropArea files={files} onFiles={setFiles} maxMb={maxMb} active={active} />;
}

it("collects chosen files as chips that can be removed", async () => {
  const user = userEvent.setup();
  render(<Harness />);
  await user.upload(screen.getByLabelText("Choose files"), [
    new File(["Il pleut."], "Welcome letter.docx"),
    new File(["x"], "notice.pdf"),
  ]);
  const chips = screen.getByRole("list", { name: "Chosen files" });
  expect(within(chips).getAllByRole("listitem")).toHaveLength(2);
  expect(chips).toHaveTextContent("Welcome letter.docx");
  await user.click(screen.getByRole("button", { name: "Remove notice.pdf" }));
  expect(within(chips).getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getByText(/up to 4 MB each/)).toBeInTheDocument();
});

it("takes dropped files and marks the ones it cannot use", () => {
  render(<Harness maxMb={1} />);
  const area = screen.getByText("Drop files here, or click to choose").closest("label")!;
  fireEvent.dragOver(area);
  expect(area).toHaveClass("over");
  fireEvent.drop(area, {
    dataTransfer: {
      files: [
        new File(["x"], "notes.rtf"),
        new File([new Uint8Array(2 * 1024 * 1024)], "big.pdf"),
        new File([], "empty.txt"),
      ],
    },
  });
  expect(area).not.toHaveClass("over");
  expect(screen.getByText(/notes\.rtf isn't a file type Coglossa reads/)).toBeInTheDocument();
  expect(screen.getByText("big.pdf is 2 MB, and the limit is 1 MB.")).toBeInTheDocument();
  expect(screen.getByText("empty.txt is empty.")).toBeInTheDocument();
});

it("words sizes and skips the limit when the server's is unknown", () => {
  expect(sizeText(10)).toBe("1 KB");
  expect(sizeText(300 * 1024)).toBe("300 KB");
  expect(sizeText(1.5 * 1024 * 1024)).toBe("1.5 MB");
  expect(fileProblem(new File([new Uint8Array(10)], "a.txt"), null)).toBeNull();
});

it("takes PowerPoint and Excel files and names them (CGL-110)", () => {
  expect(fileProblem(new File(["x"], "Slides.PPTX"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "Budget.xlsx"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "old.xls"), null)).toBe(
    "old.xls isn't a file type Coglossa reads (Word, PowerPoint, Excel, OpenDocument (ODT, ODS, ODP), PDF, text, Markdown, HTML, EPUB, subtitles (SRT, VTT), app text files (JSON, RESX) or translation tool files (XLIFF)).",
  );
  render(<DropArea files={[]} onFiles={() => {}} maxMb={null} />);
  expect(screen.getByLabelText("Choose files")).toHaveAttribute(
    "accept",
    ".txt,.md,.markdown,.docx,.html,.htm,.xhtml,.epub,.pdf,.pptx,.xlsx,.odt,.ods,.odp,.srt,.vtt,.json,.resx,.xlf,.xliff",
  );
  expect(
    screen.getByText(
      "Word, PowerPoint, Excel, OpenDocument (ODT, ODS, ODP), PDF, text, Markdown, HTML, EPUB, subtitles (SRT, VTT), app text files (JSON, RESX) or translation tool files (XLIFF)",
    ),
  ).toBeInTheDocument();
});

it("takes app text files: JSON and RESX (CGL-163)", () => {
  expect(fileProblem(new File(["x"], "en.JSON"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "Strings.resx"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "data.xml"), null)).toBe(
    `data.xml isn't a file type Coglossa reads (${FILE_KINDS}).`,
  );
  expect(fileProblem(new File(["x"], "letter.rtf"), null)).not.toBeNull();
  expect(fileKinds(true)).toBe(
    "Word, PowerPoint, Excel, OpenDocument (ODT, ODS, ODP), PDF, text, Markdown, HTML, EPUB, subtitles (SRT, VTT), app text files (JSON, RESX), translation tool files (XLIFF) or pictures of text (PNG, JPEG, TIFF)",
  );
});

it("takes a translation tool's XLIFF files (CGL-195)", () => {
  expect(fileProblem(new File(["x"], "job.XLF"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "job.xliff"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "job.sdlxliff"), null)).toBe(
    `job.sdlxliff isn't a file type Coglossa reads (${FILE_KINDS}).`,
  );
});

it("takes OpenDocument files (CGL-146)", () => {
  for (const name of ["Rapport.ODT", "ventes.ods", "slides.odp"]) {
    expect(fileProblem(new File(["x"], name), null)).toBeNull();
  }
  expect(fileProblem(new File(["x"], "dessin.odg"), null)).toBe(
    `dessin.odg isn't a file type Coglossa reads (${FILE_KINDS}).`,
  );
});

it("takes subtitle files (CGL-131)", () => {
  expect(fileProblem(new File(["x"], "Film.SRT"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "film.vtt"), null)).toBeNull();
  expect(fileProblem(new File(["x"], "film.ass"), null)).toBe(
    `film.ass isn't a file type Coglossa reads (${FILE_KINDS}).`,
  );
});

it("skips a file that is already in the list and says so", async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const input = screen.getByLabelText("Choose files");
  const letter = () => new File(["Il pleut."], "letter.docx", { lastModified: 1000 });
  await user.upload(input, [letter()]);
  await user.upload(input, [
    letter(),
    new File(["Il pleut."], "letter.docx", { lastModified: 2000 }), // same name, other file
    new File(["x"], "notice.pdf", { lastModified: 1000 }),
    new File(["x"], "notice.pdf", { lastModified: 1000 }), // twice in one drop
  ]);
  const chips = screen.getByRole("list", { name: "Chosen files" });
  expect(
    within(chips)
      .getAllByRole("listitem")
      .map((li) => li.firstChild?.textContent),
  ).toEqual(["letter.docx", "letter.docx", "notice.pdf"]);
  expect(screen.getByRole("status")).toHaveTextContent("Already added: letter.docx, notice.pdf");
  await user.upload(input, [new File(["y"], "other.txt", { lastModified: 1 })]);
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

it("announces drop-area problems and notices politely", () => {
  render(<Harness />);
  // Live regions are announced only if they exist before their text changes.
  expect(screen.getByRole("status")).toHaveAttribute("aria-live", "polite");
  expect(screen.getByRole("list", { name: "Chosen files" })).toHaveAttribute("aria-live", "polite");
  fireEvent.drop(screen.getByText("Drop files here, or click to choose").closest("label")!, {
    dataTransfer: { files: [new File(["x"], "notes.rtf")] },
  });
  expect(screen.getByRole("list", { name: "Chosen files" })).toHaveTextContent(
    "notes.rtf isn't a file type",
  );
});

it("clears the 'Already added' notice when a file is removed or the area is put away", async () => {
  const user = userEvent.setup();
  const { rerender } = render(<Harness />);
  const input = screen.getByLabelText("Choose files");
  const letter = () => new File(["x"], "letter.docx", { lastModified: 1000 });
  await user.upload(input, [letter()]);
  await user.upload(input, [letter()]);
  expect(screen.getByRole("status")).toHaveTextContent("Already added: letter.docx");
  await user.click(screen.getByRole("button", { name: "Remove letter.docx" }));
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
  await user.upload(input, [letter()]);
  await user.upload(input, [letter()]);
  expect(screen.getByRole("status")).toHaveTextContent("Already added");
  rerender(<Harness active={false} />);
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
  // Back on the tab, the old notice does not come back with it.
  rerender(<Harness active />);
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

it("announces only what is added to the chips", () => {
  render(<Harness />);
  expect(screen.getByRole("list", { name: "Chosen files" })).toHaveAttribute(
    "aria-relevant",
    "additions",
  );
});

it("takes pictures of text only when the server reads them (CGL-160)", () => {
  const photo = new File(["x"], "Letter.JPG");
  expect(fileProblem(photo, null)).toBe(
    "Letter.JPG is a picture, and reading text in pictures isn't set up here.",
  );
  expect(fileProblem(photo, null, ACCEPTED, FILE_KINDS, true)).toBeNull();
  expect(fileProblem(new File(["x"], "scan.tiff"), null, ACCEPTED, FILE_KINDS, true)).toBeNull();
  expect(fileProblem(new File(["x"], "anim.gif"), null, ACCEPTED, FILE_KINDS, true)).toBe(
    `anim.gif isn't a file type Coglossa reads (${fileKinds(true)}).`,
  );
  expect(fileKinds(false)).toBe(FILE_KINDS);
  expect(fileKinds(true)).toMatch(/or pictures of text \(PNG, JPEG, TIFF\)$/);
  render(<DropArea files={[photo]} onFiles={() => {}} maxMb={null} pictures />);
  expect(screen.getByLabelText("Choose files").getAttribute("accept")).toMatch(
    /\.xliff,\.png,\.jpg,\.jpeg,\.tif,\.tiff$/,
  );
  expect(screen.getByText(fileKinds(true))).toBeInTheDocument();
  expect(screen.getByRole("list", { name: "Chosen files" })).not.toHaveTextContent("picture");
});

it("takes recordings only when the server has a speech model, and never videos (CGL-198)", () => {
  const talk = new File(["x"], "Talk.MP3");
  expect(fileProblem(talk, null)).toBe(
    "Talk.MP3 is a recording, and turning speech into text isn't set up here.",
  );
  expect(fileProblem(talk, null, ACCEPTED, FILE_KINDS, false, true)).toBeNull();
  for (const name of ["memo.m4a", "call.wav"]) {
    expect(fileProblem(new File(["x"], name), null, ACCEPTED, FILE_KINDS, false, true)).toBeNull();
  }
  const film = new File(["x"], "film.mov");
  expect(fileProblem(film, null, ACCEPTED, FILE_KINDS, false, true)).toBe(
    "film.mov is a video. Save its sound as an audio file (WAV, MP3 or M4A) and add that instead.",
  );
  expect(fileProblem(film, null)).toBe("film.mov is a video, and videos aren't read here.");
  expect(fileProblem(new File(["x"], "a.ogg"), null, ACCEPTED, FILE_KINDS, false, true)).toBe(
    `a.ogg isn't a file type Coglossa reads (${fileKinds(false, true)}).`,
  );
  expect(fileKinds(false, true)).toMatch(
    /, translation tool files \(XLIFF\) or recordings of speech \(WAV, MP3, M4A\)$/,
  );
  expect(fileKinds(true, true)).toMatch(
    /, pictures of text \(PNG, JPEG, TIFF\) or recordings of speech \(WAV, MP3, M4A\)$/,
  );
  render(<DropArea files={[talk]} onFiles={() => {}} maxMb={null} audio />);
  expect(screen.getByLabelText("Choose files").getAttribute("accept")).toMatch(
    /\.xliff,\.wav,\.mp3,\.m4a$/,
  );
  expect(screen.getByText(fileKinds(false, true))).toBeInTheDocument();
  expect(screen.getByRole("list", { name: "Chosen files" })).not.toHaveTextContent("recording");
});

it("marks a picture it can't take in plain words", () => {
  render(<DropArea files={[new File(["x"], "page.png")]} onFiles={() => {}} maxMb={null} />);
  expect(screen.getByRole("list", { name: "Chosen files" })).toHaveTextContent(
    "page.png is a picture, and reading text in pictures isn't set up here.",
  );
});

it("takes only files of translations to check when asked to (CGL-145)", () => {
  const problem = (name: string) =>
    fileProblem(new File(["x"], name), null, CHECK_ACCEPTED, CHECK_KINDS);
  expect(problem("memory.TMX")).toBeNull();
  expect(problem("pairs.csv")).toBeNull();
  expect(problem("pairs.xlsx")).toBeNull();
  expect(problem("page.png")).toMatch(/^page\.png isn't a file type Coglossa reads \(TMX/);
  expect(problem("letter.docx")).toBe(
    "letter.docx isn't a file type Coglossa reads (TMX, or CSV or Excel with the original and its translation side by side).",
  );
  render(
    <DropArea
      files={[new File(["x"], "notes.txt")]}
      onFiles={() => {}}
      maxMb={null}
      types={CHECK_ACCEPTED}
      kinds={CHECK_KINDS}
      chooseLabel="Choose translations to check"
    />,
  );
  expect(screen.getByLabelText("Choose translations to check")).toHaveAttribute(
    "accept",
    ".tmx,.csv,.xlsx",
  );
  expect(screen.getByText(/notes\.txt isn't a file type Coglossa reads \(TMX/)).toBeInTheDocument();
});

it("takes one file at a time when it is for one file, a new one replacing it (CGL-285)", async () => {
  function One() {
    const [files, setFiles] = useState<File[]>([]);
    const single = { prompt: "Drop the original here", listLabel: "The original" };
    return <DropArea files={files} onFiles={setFiles} maxMb={4} single={single} />;
  }
  const user = userEvent.setup();
  render(<One />);
  const input = screen.getByLabelText("Choose files");
  expect(input).not.toHaveAttribute("multiple");
  expect(screen.getByText(/up to 4 MB for both files/)).toBeInTheDocument();
  await user.upload(input, new File(["a"], "one.docx"));
  const chips = screen.getByRole("list", { name: "The original" });
  expect(chips).toHaveTextContent("one.docx");
  fireEvent.drop(screen.getByText("Drop the original here").closest("label")!, {
    dataTransfer: { files: [new File(["b"], "two.docx"), new File(["c"], "three.docx")] },
  });
  expect(within(chips).getAllByRole("listitem")).toHaveLength(1);
  expect(chips).toHaveTextContent("two.docx");
});

it("names what it takes of an original and its translation, pictures too when they are read", () => {
  expect(fileKinds(false, false, TWO_FILES_KINDS)).toBe(TWO_FILES_KINDS);
  expect(fileKinds(true, false, TWO_FILES_KINDS)).toMatch(
    /subtitles \(SRT, VTT\), app text files \(JSON, RESX\) or pictures of text \(PNG, JPEG, TIFF\)$/,
  );
  const problem = (name: string, pictures = false) =>
    fileProblem(new File(["x"], name), 4, TWO_FILES_ACCEPTED, TWO_FILES_KINDS, pictures);
  expect(problem("a.docx")).toBeNull();
  expect(problem("a.png", true)).toBeNull();
  for (const name of ["a.png", "a.xliff", "a.tmx", "a.mp3"]) {
    expect(problem(name)).toBe(`${name} isn't a file type Coglossa reads (${TWO_FILES_KINDS}).`);
  }
});
