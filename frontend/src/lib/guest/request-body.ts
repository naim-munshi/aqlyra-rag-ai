export type Turn = { role: "user" | "assistant"; content: string };

// Both the public proxy and signed API enforce the UTF-8 size of the JSON.
const maxBodyBytes = 20_000;

export function guestRequestBody(message: string, turns: readonly Turn[]): string {
  const encoder = new TextEncoder();
  const history = turns.slice(-4);
  for (;;) {
    const body = JSON.stringify({ message, history });
    if (encoder.encode(body).byteLength <= maxBodyBytes) return body;
    if (!history.length) throw new RangeError("Guest message exceeds request size");
    history.splice(0, 2);
  }
}
