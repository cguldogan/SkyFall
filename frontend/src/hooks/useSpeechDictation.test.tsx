import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PromptComposer } from "../components/PromptComposer";
import type { MachineInfo } from "../types";
import {
  buildTranscriptFromResults,
  joinTranscript,
  type SpeechRecognitionErrorEventLike,
  type SpeechRecognitionEventLike,
  type SpeechRecognitionLike,
  type SpeechRecognitionResultListLike,
} from "./useSpeechDictation";

class MockSpeechRecognition implements SpeechRecognitionLike {
  static instances: MockSpeechRecognition[] = [];

  continuous = false;
  interimResults = false;
  lang = "";
  started = false;
  stopped = false;
  aborted = false;

  onstart: (() => void) | null = null;
  onaudiostart: (() => void) | null = null;
  onspeechstart: (() => void) | null = null;
  onspeechend: (() => void) | null = null;
  onaudioend: (() => void) | null = null;
  onend: (() => void) | null = null;
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null = null;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null = null;

  constructor() {
    MockSpeechRecognition.instances.push(this);
  }

  start(): void {
    this.started = true;
    this.onstart?.();
  }

  stop(): void {
    this.stopped = true;
    this.onend?.();
  }

  abort(): void {
    this.aborted = true;
  }

  emitResults(entries: Array<{ transcript: string; isFinal: boolean }>): void {
    const list: Record<number, { isFinal: boolean; length: number; 0: { transcript: string } }> = {};
    entries.forEach((e, i) => {
      list[i] = { isFinal: e.isFinal, length: 1, 0: { transcript: e.transcript } };
    });
    const results = Object.assign(list, {
      length: entries.length,
    }) as unknown as SpeechRecognitionResultListLike;
    this.onresult?.({ resultIndex: 0, results });
  }
}

const SAMPLE_MACHINE: MachineInfo = {
  id: "win-1",
  name: "Windows Node",
  os: "windows",
  tier: 1,
  transport: "spacesd",
  host: "100.64.0.10",
  tags: [],
  description: "",
  allowed_callers: [],
  policy: {
    allow_shell: true,
    allow_files: true,
    allow_foreground: true,
    require_approval_for_shell: false,
    require_approval_for_foreground: false,
    require_approval_for_actions: false,
    allowed_apps: [],
    denied_apps: [],
  },
  health: null,
  active_owner: null,
  latest_frame: null,
};

function installMockPermissions(state: "granted" | "prompt" | "denied") {
  Object.defineProperty(navigator, "permissions", {
    configurable: true,
    value: {
      query: vi.fn().mockResolvedValue({
        state,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }),
    },
  });
}

function installMockAudioDevices(hasInput: boolean) {
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      enumerateDevices: vi.fn().mockResolvedValue(
        hasInput ? [{ kind: "audioinput", deviceId: "mic-1", label: "Built-in Mic" }] : []
      ),
    },
  });
}

function renderComposer(overrides: Partial<React.ComponentProps<typeof PromptComposer>> = {}) {
  const onRun = vi.fn().mockResolvedValue(true);
  const onEnhance = vi.fn().mockResolvedValue("Enhanced: Open https://www.bbc.com in Chrome");
  const utils = render(
    <PromptComposer
      machines={[SAMPLE_MACHINE]}
      selectedMachine={SAMPLE_MACHINE}
      targetChoice="__selected__"
      autoApprove={true}
      autoEnhance={false}
      visionSupported={true}
      visionOverride={false}
      submitting={false}
      enhancing={false}
      onTargetChange={vi.fn()}
      onAutoApproveChange={vi.fn()}
      onAutoEnhanceChange={vi.fn()}
      onVisionOverrideChange={vi.fn()}
      onEnhance={onEnhance}
      onRun={onRun}
      displayMachineName={(m) => m.name}
      {...overrides}
    />
  );
  return { ...utils, onRun, onEnhance };
}

describe("useSpeechDictation & PromptComposer", () => {
  beforeEach(() => {
    MockSpeechRecognition.instances = [];
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: true });
    (window as unknown as Record<string, unknown>).webkitSpeechRecognition = MockSpeechRecognition;
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    installMockPermissions("granted");
    installMockAudioDevices(true);
  });

  afterEach(() => {
    cleanup();
    delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  });

  it("rebuilds full transcript cleanly without duplicating re-emitted final chunks", () => {
    const list = {
      0: { isFinal: true, length: 1, 0: { transcript: "navigate to" } },
      1: { isFinal: false, length: 1, 0: { transcript: "bbc.com" } },
      length: 2,
    } as unknown as SpeechRecognitionResultListLike;
    expect(buildTranscriptFromResults(list).combined).toBe("navigate to bbc.com");
    expect(joinTranscript("Please", "navigate to bbc.com")).toBe("Please navigate to bbc.com");
  });

  it("streams dictated speech into the composer textarea and runs task cleanly", async () => {
    const { onRun } = renderComposer();
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "Please" } });

    const dictateBtn = screen.getByRole("button", { name: /dictate/i });
    fireEvent.click(dictateBtn);

    expect(MockSpeechRecognition.instances.length).toBe(1);
    const rec = MockSpeechRecognition.instances[0];
    expect(rec.started).toBe(true);
    expect(rec.continuous).toBe(true);
    expect(rec.interimResults).toBe(true);

    act(() => {
      rec.onaudiostart?.();
    });
    expect(screen.getByRole("status").textContent).toContain("Mic active");

    act(() => {
      rec.onspeechstart?.();
      rec.emitResults([{ transcript: "navigate to bbc.com", isFinal: true }]);
    });
    expect(textarea.value).toBe("Please navigate to bbc.com");

    // Running task stops active mic and submits dictated text
    fireEvent.click(screen.getByRole("button", { name: /run task/i }));
    await waitFor(() => expect(onRun).toHaveBeenCalledWith("Please navigate to bbc.com"));
    expect(rec.stopped).toBe(true);
  });

  it("blocks dictation and explains clearly when mic permission is denied", async () => {
    installMockPermissions("denied");
    renderComposer();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /dictate/i }).title).toContain("denied");
    });

    fireEvent.click(screen.getByRole("button", { name: /dictate/i }));
    expect(MockSpeechRecognition.instances.length).toBe(0);
    expect(screen.getByRole("alert").textContent).toContain("permission denied");
  });

  it("surfaces no-speech, network, and silent-end diagnostics instead of doing nothing", () => {
    renderComposer();

    // 1. no-speech error is surfaced (never swallowed!)
    fireEvent.click(screen.getByRole("button", { name: /dictate/i }));
    const rec1 = MockSpeechRecognition.instances[0];
    act(() => {
      rec1.onerror?.({ error: "no-speech" });
    });
    expect(screen.getByRole("alert").textContent).toContain("No speech detected");

    // 2. network error explains Chromium fork limitation
    fireEvent.click(screen.getByRole("button", { name: /dictate/i }));
    const rec2 = MockSpeechRecognition.instances[1];
    act(() => {
      rec2.onerror?.({ error: "network" });
    });
    expect(screen.getByRole("alert").textContent).toContain("network error");

    // 3. Silent onend with 0 transcript shows diagnostic status
    fireEvent.click(screen.getByRole("button", { name: /dictate/i }));
    const rec3 = MockSpeechRecognition.instances[2];
    act(() => {
      rec3.onend?.();
    });
    expect(screen.getByRole("alert").textContent).toContain("Dictation ended with no transcript");
  });

  it("warns when opened outside a Secure Context", () => {
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: false });
    renderComposer();
    fireEvent.click(screen.getByRole("button", { name: /dictate/i }));
    expect(MockSpeechRecognition.instances.length).toBe(0);
    expect(screen.getByRole("alert").textContent).toContain("Secure Context");
  });

  it("disables Dictate button cleanly when browser lacks Web Speech API", () => {
    delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
    renderComposer();
    const btn = screen.getByRole("button", { name: /dictate/i }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
  });

  it("auto-enhances dictated prompt before running when autoEnhance is enabled", async () => {
    const { onEnhance, onRun } = renderComposer({ autoEnhance: true });
    fireEvent.click(screen.getByRole("button", { name: /dictate/i }));
    const rec = MockSpeechRecognition.instances[0];
    act(() => {
      rec.emitResults([{ transcript: "open bbc.com", isFinal: true }]);
    });

    fireEvent.click(screen.getByRole("button", { name: /run task/i }));
    await waitFor(() => expect(onEnhance).toHaveBeenCalledWith("open bbc.com"));
    await waitFor(() =>
      expect(onRun).toHaveBeenCalledWith("Enhanced: Open https://www.bbc.com in Chrome")
    );
  });

  it("uses local Whisper MediaRecorder flow when localSttAvailable is true (works in Brave/Firefox)", async () => {
    // Even without SpeechRecognition at all, local Whisper works via MediaRecorder!
    delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;

    const trackStop = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({
          getTracks: () => [{ stop: trackStop }],
        }),
        enumerateDevices: vi.fn().mockResolvedValue([{ kind: "audioinput" }]),
      },
    });

    class MockMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((ev: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["fake-audio"], { type: "audio/webm" }) });
        this.onstop?.();
      }
    }
    (window as unknown as Record<string, unknown>).MediaRecorder = MockMediaRecorder;

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, text: "Navigate to bbc.com", duration_ms: 180 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    try {
      const { onRun } = renderComposer({ localSttAvailable: true });
      const dictateBtn = screen.getByRole("button", { name: /dictate/i });
      expect((dictateBtn as HTMLButtonElement).disabled).toBe(false);

      fireEvent.click(dictateBtn);
      await waitFor(() => {
        expect(screen.getByRole("status").textContent).toContain("local Whisper");
      });

      // Clicking Run Task while recording automatically stops, transcribes via /api/v1/stt/transcribe, and submits!
      fireEvent.click(screen.getByRole("button", { name: /run task/i }));
      await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/v1/stt/transcribe?lang=auto", expect.anything()));
      await waitFor(() => expect(onRun).toHaveBeenCalledWith("Navigate to bbc.com"));
      expect(trackStop).toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
      delete (window as unknown as Record<string, unknown>).MediaRecorder;
    }
  });
});
