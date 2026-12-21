import assert from "node:assert/strict";
import test from "node:test";
import {
  reportEditorError,
  type EditorErrors,
} from "../../../apps/web/src/features/providers/editorValidity.ts";

test("either editor's error blocks saving until that editor reports it fixed", () => {
  let errors: EditorErrors = { capabilities: "", weights: "" };
  const report = (editor: keyof EditorErrors, message: string) => {
    const [next, error] = reportEditorError(errors, editor, message);
    errors = next;
    return error;
  };
  assert.equal(report("weights", "steps"), "steps");
  assert.equal(report("capabilities", ""), "steps", "a valid capabilities edit kept the weights error");
  assert.equal(report("capabilities", "durations"), "durations");
  assert.equal(report("weights", ""), "durations", "a valid weights edit kept the capabilities error");
  assert.equal(report("capabilities", ""), "");
});
