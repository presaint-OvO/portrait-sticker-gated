// Keep the first five columns identical to portrait-sticker-qa v2.
const CSV = (() => {
  const encode = s => /^'|^\s*[=+@-]/.test(s) ? "'" + s : s;
  const decode = s => /^'(?:'|\s*[=+@-])/.test(s) ? s.slice(1) : s;
  function serialize(fields, rows) {
    const line = values => values.map(s => '"' + encode(String(s ?? "")).replaceAll('"','""') + '"').join(",");
    return "\uFEFF" + [line(fields), ...rows.map(r => line(fields.map(k => r[k])))].join("\r\n") + "\r\n";
  }
  function parse(input) {
    const text = input.replace(/^\uFEFF/, "");
    const rows = [];
    let row = [], value = "", quoted = false, closed = false;
    function field() {
      row.push(decode(value));
      value = "";
      closed = false;
    }
    function end() {
      field();
      if (row.some(s => s.trim())) rows.push(row);
      row = [];
    }
    for (let i=0; i<text.length; i++) {
      const ch = text[i];
      if (quoted) {
        if (ch !== '"') value += ch;
        else if (text[i+1] === '"') { value += ch; i++; }
        else { quoted=false; closed=true; }
      } else if (ch === ",") field();
      else if (ch === "\n" || ch === "\r") {
        if (ch === "\r" && text[i+1] === "\n") i++;
        end();
      } else if (ch === '"' && !closed && !value) quoted=true;
      else if (closed || ch === '"') throw Error("CSV 引号格式错误");
      else value += ch;
    }
    if (quoted) throw Error("CSV 引号尚未闭合");
    end();
    return rows;
  }

  function read(input, samples, emotions) {
    const [header, ...rows] = parse(input);
    const columns = (header || []).map(s => s.trim().toLowerCase());
    const required = ["id","emotion","verdict","sheet_sha256"];
    if (columns.length !== new Set(columns).size || required.some(k => !columns.includes(k)))
      throw Error("CSV 表头需包含唯一的 id、emotion、verdict、sheet_sha256 列");
    const names = new Map(emotions);
    const hashes = new Map(samples.map(s => [s.id,s.sheet_sha256]));
    const result = {rows:[], invalid:0, blank:0, mismatch:0};
    for (const row of rows) {
      if (row.length !== columns.length) { result.invalid++; continue; }
      const val = k => (row[columns.indexOf(k)] || "").trim();
      const id=val("id"), emotion=val("emotion"), verdict=val("verdict"), sheet_sha256=val("sheet_sha256");
      if (!hashes.has(id) || !names.has(emotion)) { result.invalid++; continue; }
      if (hashes.get(id) !== sheet_sha256) { result.mismatch++; continue; }
      if (!verdict) { result.blank++; continue; }
      const reason_tags = verdict==="failed" ? val("reason_tags").split("|").map(s=>s.trim()).filter(Boolean).join("|") : "";
      const reason_text = verdict==="failed" ? val("reason_text") : "";
      if (!["pass","unsure","failed"].includes(verdict) || reason_tags.length>1000 || reason_text.length>2000) {
        result.invalid++; continue;
      }
      result.rows.push({id, emotion, label:names.get(emotion), verdict, sheet_sha256,
        reason_tags, reason_text, marked_at:val("marked_at"), source:val("source")});
    }
    return result;
  }
  return {serialize,read};
})();
