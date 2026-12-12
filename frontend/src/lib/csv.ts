/** Parses the first `limit` records of CSV text, honouring quotes (commas and newlines inside them). */
export function parseCsvHead(text: string, limit: number): string[][] {
  const records: string[][] = [];
  let record: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length && records.length < limit; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch !== '"') field += ch;
      else if (text[i + 1] === '"') { field += '"'; i++; }
      else quoted = false;
    } else if (ch === '"' && field === "") quoted = true;
    else if (ch === ",") { record.push(field); field = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      record.push(field);
      if (record.length > 1 || record[0] !== "") records.push(record);  // skip blank lines
      record = [];
      field = "";
    } else field += ch;
  }
  if (records.length < limit && (field !== "" || record.length)) records.push([...record, field]);
  return records;
}

/** Writes records back to CSV, quoting wherever a value needs it. */
export function toCsv(records: string[][]): string {
  return records
    .map(r => r.map(v => (/[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v)).join(","))
    .join("\n") + "\n";
}
