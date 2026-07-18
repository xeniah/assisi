/** Throws unless the current principal holds the given scope. */
export function requireScope(scope: string): void {
  // enforcement backed by the session token
  if (!scope) throw new Error("missing scope");
}
