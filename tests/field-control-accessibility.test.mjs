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

function jsxAttribute(node, name) {
  return node.attributes.properties.find(
    (attribute) => ts.isJsxAttribute(attribute) && attribute.name.getText() === name,
  )?.initializer;
}

for (const [path, labels] of [
  ["users/users-view.tsx", ["Name", "Email", "Phone", "Tags"]],
  ["outbound/outbound-view.tsx", ["Campaign name", "Phone number"]],
  ["workflow/workflow-view.tsx", ["Title"]],
]) {
  test(path + " binds visible field labels to their inputs", () => {
    const url = new URL("../src/components/" + path, import.meta.url);
    const tree = ts.createSourceFile(path, readFileSync(url, "utf8"), ts.ScriptTarget.Latest, true);
    const ids = new Map();
    function visit(node) {
      const field = ts.isJsxElement(node) ? node.openingElement :
        ts.isJsxSelfClosingElement(node) ? node : null;
      if (field?.tagName.getText() === "Field") {
        const label = jsxAttribute(field, "label");
        if (label && ts.isStringLiteral(label) && labels.includes(label.text)) {
          const forId = jsxAttribute(field, "htmlFor");
          assert.ok(forId, label.text + " must label a native input");
          const render = jsxAttribute(field, "renderControl");
          if (render) {
            const callback = render.expression;
            assert.ok(callback && ts.isArrowFunction(callback));
            const input = ts.isParenthesizedExpression(callback.body) ?
              callback.body.expression : callback.body;
            assert.ok(ts.isJsxSelfClosingElement(input) && input.tagName.getText() === "Input");
            assert.ok(input.attributes.properties.some((attribute) =>
              ts.isJsxSpreadAttribute(attribute) &&
              attribute.expression.getText() === callback.parameters[0].name.getText(),
            ), label.text + " must spread Field's ID and description onto the input");
          } else {
            const input = node.children.find(
              (child) => ts.isJsxSelfClosingElement(child) && child.tagName.getText() === "Input",
            );
            const id = input && jsxAttribute(input, "id");
            assert.ok(id, label.text + " input must have an ID");
            assert.equal(forId.getText(), id.getText(), label.text + " label must match the input ID");
          }
          assert.ok(!ids.has(label.text), label.text + " must label one input");
          ids.set(label.text, forId.getText());
        }
      }
      ts.forEachChild(node, visit);
    }
    visit(tree);
    assert.deepEqual([...ids.keys()].sort(), [...labels].sort());
    assert.equal(new Set(ids.values()).size, labels.length, "each field needs a separate ID");
  });
}
