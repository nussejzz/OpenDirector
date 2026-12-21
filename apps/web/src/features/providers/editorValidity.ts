export type EditorErrors = Readonly<Record<"capabilities" | "weights", string>>;

export function reportEditorError(
  errors: EditorErrors,
  editor: keyof EditorErrors,
  message: string,
): [EditorErrors, string] {
  const next = { ...errors, [editor]: message };
  return [next, next.capabilities || next.weights];
}
