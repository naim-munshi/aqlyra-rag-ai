import assert from "node:assert/strict";
import test from "node:test";

import {
  browserSpeechIsSupported,
  startBrowserVoiceMode,
} from "../src/components/voice/browser-voice-mode.ts";

test("browser voice opt-in sends finalized transcript to owned chat and handles playback", async () => {
  const originalWindow = globalThis.window;
  const originalUtterance = globalThis.SpeechSynthesisUtterance;
  const originalFetch = globalThis.fetch;
  const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const calls = [];
  let microphone = null;
  const recognitions = [];
  let spoken = "";
  let stopped = 0;

  class Recognition {
    constructor() { recognitions.push(this); }
    start() { microphone = { lang: this.lang, onresult: (event) => this.onresult?.(event) }; }
    stop() {}
    abort() { stopped += 1; }
  }
  class Utterance {
    constructor(text) { this.text = text; }
  }
  globalThis.window = {
    SpeechRecognition: Recognition,
    SpeechSynthesisUtterance: Utterance,
    speechSynthesis: {
      speak(utterance) {
        spoken = utterance.text;
        utterance.onend?.();
      },
      cancel() {},
    },
  };
  globalThis.SpeechSynthesisUtterance = Utterance;
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: { language: "en-US" },
  });
  globalThis.fetch = async (url, options) => {
    calls.push({ url, body: JSON.parse(options.body) });
    if (url === "/api/conversations") {
      return { ok: true, json: async () => ({ id: "owned-conversation" }) };
    }
    return {
      ok: true,
      json: async () => ({
        assistant_message: { content: "Answer grounded in current chat." },
      }),
    };
  };
  const transcripts = [];
  try {
    assert.equal(browserSpeechIsSupported(), true);
    const handle = await startBrowserVoiceMode({
      mode: "normal",
      conversationId: null,
      documentIds: [],
      onConversationStarted(id) { assert.equal(id, "owned-conversation"); },
      onUserTranscript(text, final) {
        if (final) transcripts.push(text);
      },
      onAgentTranscript(text, final) {
        if (final) transcripts.push(text);
      },
      onState() {},
      onError(reason) { throw new Error(reason); },
      onStopped() {},
    });
    await new Promise(resolve => setTimeout(resolve, 200));
    // First-turn speech recognition follows the device locale; the first
    // Bengali transcript is the evidence used to switch the next turn.
    assert.equal(microphone?.lang, "en-US");
    microphone.onresult({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: "আমার কথা বলো" } }],
    });
    assert.equal(recognitions[0]?.lang, "bn-BD");
    await new Promise(resolve => setTimeout(resolve, 40));
    assert.deepEqual(calls.map(call => call.url), [
      "/api/conversations",
      "/api/conversations/owned-conversation/messages",
    ]);
    assert.equal(calls[1].body.content, "আমার কথা বলো");
    assert.equal(spoken, "Answer grounded in current chat.");
    assert.deepEqual(transcripts, [
      "আমার কথা বলো", "Answer grounded in current chat.",
    ]);
    handle.stop();
    assert.ok(stopped >= 1);
  } finally {
    globalThis.window = originalWindow;
    globalThis.SpeechSynthesisUtterance = originalUtterance;
    globalThis.fetch = originalFetch;
    if (originalNavigator) {
      Object.defineProperty(globalThis, "navigator", originalNavigator);
    } else {
      delete globalThis.navigator;
    }
  }
});

test("unsupported browser speech does not start a microphone", () => {
  const originalWindow = globalThis.window;
  try {
    globalThis.window = {};
    assert.equal(browserSpeechIsSupported(), false);
  } finally {
    globalThis.window = originalWindow;
  }
});
