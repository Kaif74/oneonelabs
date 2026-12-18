import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const jsx = (type, props) => ({ type, props });
const source = readFileSync(new URL("../src/components/ui/input.tsx", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
});
const exports = {};
new Function("require", "exports", outputText)((module) => {
  if (module === "react/jsx-runtime") return { jsx, jsxs: jsx };
  if (module === "@/lib/utils") return { cn: (...classes) => classes.filter(Boolean).join(" ") };
  return {};
}, exports);

test("labels and rendered field annotations share the control's stable ID", () => {
  const { Field, Label } = exports;
  let attributes;
  const id = "workspace-name";
  const tree = Field({
    label: "Workspace name", htmlFor: id, hint: "Hint", description: "Description",
    error: "The workspace needs a name.",
    renderControl: (props) => {
      attributes = props;
      return jsx("input", props);
    },
  });
  const [label, , description, error] = tree.props.children;
  const [actualLabel, hint] = Label(label.props).props.children;
  assert.equal(actualLabel.props.htmlFor, id);
  assert.deepEqual(attributes, {
    id,
    "aria-describedby": [hint.props.id, description.props.id, error.props.id].join(" "),
    "aria-invalid": true,
  });
  assert.equal(error.props.role, "alert");
  assert.equal(error.props.children, "The workspace needs a name.");
});

test("a correction removes error state and legacy children still render unchanged", () => {
  const { Field } = exports;
  let attributes;
  Field({
    label: "Agent name", htmlFor: "agent-name", error: null,
    renderControl: (props) => { attributes = props; return jsx("input", props); },
  });
  assert.deepEqual(attributes, {
    id: "agent-name", "aria-describedby": undefined, "aria-invalid": undefined,
  });
  const child = jsx("button", { children: "Existing select trigger" });
  const legacy = Field({ label: "Existing field", children: child });
  assert.equal(legacy.props.children[1], child);
  assert.equal(legacy.props.children[0].props.htmlFor, undefined);
});
