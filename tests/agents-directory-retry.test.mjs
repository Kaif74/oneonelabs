import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const jsx = (type, props) => ({ type, props });

function load(path, dependencies) {
  const source = readFileSync(new URL("../src/" + path, import.meta.url), "utf8");
  const result = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  });
  const exports = {};
  new Function("require", "exports", result.outputText)(
    (id) => id === "react/jsx-runtime" ? { jsx, jsxs: jsx } : dependencies[id],
    exports,
  );
  return exports;
}

function children(tree) {
  if (!tree || typeof tree !== "object") return [];
  if (Array.isArray(tree)) return tree.flatMap(children);
  return [tree, ...children(tree.props?.children)];
}

test("the Agents directory Try again control uses the framework refetch instead of reset", () => {
  const { RouteError } = load("components/common/route-error.tsx", {
    react: { useEffect: () => {} },
    "lucide-react": { AlertTriangle: "AlertTriangle" },
    "@/components/ui/button": { Button: "Button" },
    "@/components/ui/card": { Card: "Card", CardContent: "CardContent" },
  });
  const boundary = load("app/(workspace)/agents/error.tsx", {
    "@/components/common/route-error": { RouteError },
  }).default;
  const error = new Error("Temporary fixture failure");
  const calls = [];
  const fallback = boundary({
    error,
    retry: () => calls.push("retry"),
    reset: () => calls.push("reset"),
  });
  assert.equal(fallback.type, RouteError);
  assert.equal(fallback.props.error, error);
  const button = children(fallback.type(fallback.props)).find(
    (node) => node.type === "Button" && node.props.children === "Try again",
  );
  button.props.onClick();
  assert.deepEqual(calls, ["retry"]);
});
