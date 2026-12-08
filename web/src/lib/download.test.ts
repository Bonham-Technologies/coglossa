import { downloadName, saveFile } from "./download";

describe("downloadName", () => {
  it("reads the exact UTF-8 name the server sends", () => {
    expect(
      downloadName(
        "attachment; filename=\"Caf_.en.glossary.csv\"; filename*=UTF-8''Caf%C3%A9.en.glossary.csv",
        "glossary.csv",
      ),
    ).toBe("Café.en.glossary.csv");
  });

  it("falls back to the plain name, then to the one given", () => {
    expect(downloadName('attachment; filename="terms.tbx"', "glossary.tbx")).toBe("terms.tbx");
    expect(downloadName("attachment; filename*=UTF-8''%E0%A4%A", "glossary.tbx")).toBe(
      "glossary.tbx",
    );
    expect(downloadName(null, "glossary.csv")).toBe("glossary.csv");
  });
});

it("saves a file through a temporary link", () => {
  const create = vi.fn(() => "blob:file");
  const revoke = vi.fn();
  const { createObjectURL, revokeObjectURL } = URL; // jsdom has neither
  URL.createObjectURL = create;
  URL.revokeObjectURL = revoke;
  vi.useFakeTimers();
  const clicked: [string, string, boolean][] = [];
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicked.push([this.href, this.download, this.isConnected]);
  });
  const blob = new Blob(["a,b"]);
  saveFile(blob, "terms.csv");
  expect(create).toHaveBeenCalledWith(blob);
  expect(clicked).toEqual([["blob:file", "terms.csv", true]]);
  expect(document.querySelector("a[download]")).toBeNull(); // the link is gone again
  expect(revoke).not.toHaveBeenCalled(); // the browser may still be reading it
  vi.runAllTimers();
  expect(revoke).toHaveBeenCalledWith("blob:file");
  click.mockRestore();
  vi.useRealTimers();
  Object.assign(URL, { createObjectURL, revokeObjectURL });
});
