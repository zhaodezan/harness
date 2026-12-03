type ClipboardTable = { rows: string[][] } | { malformed: true };

// Excel's plain-text clipboard format is TSV; cells containing tabs or line
// breaks may be quoted, and quotes inside a quoted cell are doubled.
export function parseDatasetClipboard(text: string): ClipboardTable | null {
  if (!text.includes('\t')) return null;
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let state: 'start' | 'plain' | 'quoted' | 'closed' = 'start';
  let hasColumnSeparator = false;
  let endedRow = false;
  let malformed = false;
  const endCell = () => {
    row.push(cell);
    cell = '';
    state = 'start';
  };

  for (let index = 0; index < text.length; index++) {
    const char = text[index];
    endedRow = false;
    if (state === 'quoted') {
      if (char === '"' && text[index + 1] === '"') { cell += '"'; index++; }
      else if (char === '"') state = 'closed';
      else if (char === '\r') {
        cell += '\n';
        if (text[index + 1] === '\n') index++;
      } else cell += char;
    } else if (char === '\t') {
      hasColumnSeparator = true;
      endCell();
    } else if (char === '\n' || char === '\r') {
      if (char === '\r' && text[index + 1] === '\n') index++;
      endCell();
      rows.push(row);
      row = [];
      endedRow = true;
    } else if (state === 'start' && char === '"') {
      state = 'quoted';
    } else {
      if (state === 'closed') malformed = true;
      state = 'plain';
      cell += char;
    }
  }

  if (!hasColumnSeparator) return null;
  if (state === 'quoted' || malformed) return { malformed: true };
  if (!endedRow) {
    endCell();
    rows.push(row);
  }
  return { rows };
}
