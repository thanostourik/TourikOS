const ts = require("/opt/node-packages/node_modules/typescript");
const fs = require("node:fs");

const path = process.argv[2];
const kinds = {".ts": ts.ScriptKind.TS, ".mts": ts.ScriptKind.TS, ".cts": ts.ScriptKind.TS, ".tsx": ts.ScriptKind.TSX,
  ".jsx": ts.ScriptKind.JSX};
const kind = kinds[path.slice(path.lastIndexOf(".")).toLowerCase()] ?? ts.ScriptKind.JS;
const source = ts.createSourceFile(path, fs.readFileSync(path, "utf8"), ts.ScriptTarget.Latest, false, kind);
console.log(source.parseDiagnostics.slice(0, 3).map((diagnostic) => {
  const {line, character} = source.getLineAndCharacterOfPosition(diagnostic.start);
  return `line ${line + 1}, column ${character + 1}: ${ts.flattenDiagnosticMessageText(diagnostic.messageText, " ")}`;
}).join("; "));
