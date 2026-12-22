import { useCallback, useEffect, useRef, useState } from "react";

export interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

export interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

export interface SpeechRecognitionResultListLike {
  length: number;
  [index: number]: SpeechRecognitionResultLike;
}

export interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: SpeechRecognitionResultListLike;
}

export interface SpeechRecognitionErrorEventLike {
  error: string;
  message?: string;
}

export interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onstart: (() => void) | null;
  onaudiostart: (() => void) | null;
  onspeechstart: (() => void) | null;
  onspeechend: (() => void) | null;
  onaudioend: (() => void) | null;
  onend: (() => void) | null;
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

export type SpeechRecognitionCtor = new () => SpeechRecognitionLike;
export type MicPermissionState = "granted" | "prompt" | "denied" | "unsupported" | "unknown";

export function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export function joinTranscript(base: string, addition: string): string {
  const b = base.trimEnd();
  const a = addition.trimStart();
  if (!b) return a;
  if (!a) return b;
  return `${b} ${a}`;
}

export function buildTranscriptFromResults(results: SpeechRecognitionResultListLike): {
  finalText: string;
  interimText: string;
  combined: string;
} {
  let finalText = "";
  let interimText = "";
  for (let i = 0; i < results.length; i++) {
    const res = results[i];
    const piece = res?.[0]?.transcript || "";
    if (!piece) continue;
    if (res.isFinal) {
      finalText = joinTranscript(finalText, piece);
    } else {
      interimText = joinTranscript(interimText, piece);
    }
  }
  return {
    finalText,
    interimText,
    combined: joinTranscript(finalText, interimText),
  };
}

export async function queryMicrophonePermission(): Promise<MicPermissionState> {
  if (typeof navigator === "undefined" || !navigator.permissions?.query) {
    return "unsupported";
  }
  try {
    const status = await navigator.permissions.query({
      name: "microphone" as PermissionName,
    });
    if (status.state === "granted" || status.state === "prompt" || status.state === "denied") {
      return status.state;
    }
    return "unknown";
  } catch {
    return "unsupported";
  }
}

export async function hasAudioInputDevice(): Promise<boolean | null> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.enumerateDevices) {
    return null;
  }
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    return devices.some((d) => d.kind === "audioinput");
  } catch {
    return null;
  }
}

function formatSpeechError(code: string, lang: string): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone/speech permission denied. Allow mic for this site and check OS Privacy -> Microphone.";
    case "no-speech":
      return "No speech detected — check your active microphone input and speak clearly.";
    case "audio-capture":
      return "No working microphone found or mic is busy (audio-capture).";
    case "network":
      return "Browser speech service unreachable (network error). Non-Google Chromium forks (Brave/Arc/etc.) often block Web Speech — try Chrome/Safari or macOS Dictation (Fn Fn).";
    case "language-not-supported":
      return `Browser speech recognition does not support language '${lang}'.`;
    default:
      return `Dictation error: ${code}`;
  }
}

export interface UseSpeechDictationOptions {
  getBaseText: () => string;
  onTextChange: (nextText: string) => void;
}

export function useSpeechDictation({ getBaseText, onTextChange }: UseSpeechDictationOptions) {
  const supported = getSpeechRecognitionCtor() !== null;
  const isSecure = typeof window === "undefined" ? true : window.isSecureContext !== false;
  const [listening, setListening] = useState(false);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [permission, setPermission] = useState<MicPermissionState>("unknown");

  const recRef = useRef<SpeechRecognitionLike | null>(null);
  const baseTextRef = useRef("");
  const userStoppedRef = useRef(false);
  const audioStartedRef = useRef(false);
  const gotTranscriptRef = useRef(false);
  const hadErrorRef = useRef(false);
  const permissionRef = useRef<MicPermissionState>("unknown");

  const onTextChangeRef = useRef(onTextChange);
  onTextChangeRef.current = onTextChange;
  const getBaseTextRef = useRef(getBaseText);
  getBaseTextRef.current = getBaseText;

  // Monitor microphone permission state when Permissions API supports it
  useEffect(() => {
    let active = true;
    let statusObj: PermissionStatus | null = null;
    const onChange = () => {
      if (!active || !statusObj) return;
      const st = statusObj.state as MicPermissionState;
      permissionRef.current = st;
      setPermission(st);
    };

    if (typeof navigator !== "undefined" && navigator.permissions?.query) {
      navigator.permissions
        .query({ name: "microphone" as PermissionName })
        .then((st) => {
          if (!active) return;
          statusObj = st;
          const val = st.state as MicPermissionState;
          permissionRef.current = val;
          setPermission(val);
          st.addEventListener?.("change", onChange);
        })
        .catch(() => {
          if (!active) return;
          permissionRef.current = "unsupported";
          setPermission("unsupported");
        });
    } else {
      permissionRef.current = "unsupported";
      setPermission("unsupported");
    }

    return () => {
      active = false;
      statusObj?.removeEventListener?.("change", onChange);
    };
  }, []);

  const stop = useCallback(() => {
    userStoppedRef.current = true;
    const rec = recRef.current;
    if (rec) {
      try {
        rec.stop();
      } catch {
        // ignore if already stopped
      }
    }
    setListening(false);
    setStatusText(null);
  }, []);

  const start = useCallback(() => {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setError("Web Speech API is not supported in this browser (try Chrome, Edge, or Safari).");
      return;
    }
    if (typeof window !== "undefined" && window.isSecureContext === false) {
      setError(
        "Voice dictation requires a Secure Context (open via http://127.0.0.1:8490, localhost, or https://)."
      );
      return;
    }
    if (permissionRef.current === "denied") {
      setStatusText(null);
      setError(formatSpeechError("not-allowed", ""));
      return;
    }

    setError(null);

    if (recRef.current) {
      try {
        recRef.current.abort();
      } catch {
        // ignore
      }
    }

    userStoppedRef.current = false;
    audioStartedRef.current = false;
    gotTranscriptRef.current = false;
    hadErrorRef.current = false;
    baseTextRef.current = getBaseTextRef.current();

    const lang =
      typeof navigator !== "undefined" && navigator.language ? navigator.language : "en-US";
    const rec = new Ctor();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = lang;

    rec.onstart = () => {
      setListening(true);
      setStatusText("Listening…");
    };

    rec.onaudiostart = () => {
      audioStartedRef.current = true;
      setStatusText("Mic active — speak now…");
    };

    rec.onspeechstart = () => {
      setStatusText("Hearing speech…");
    };

    rec.onspeechend = () => {
      if (!userStoppedRef.current) {
        setStatusText("Processing speech…");
      }
    };

    rec.onresult = (ev) => {
      const { combined } = buildTranscriptFromResults(ev.results);
      if (combined) {
        gotTranscriptRef.current = true;
        setStatusText("Transcribing…");
        onTextChangeRef.current(joinTranscript(baseTextRef.current, combined));
      }
    };

    rec.onerror = (ev) => {
      if (ev.error === "aborted" && userStoppedRef.current) {
        return;
      }
      hadErrorRef.current = true;
      setError(formatSpeechError(ev.error, lang));
      setListening(false);
      setStatusText(null);
    };

    rec.onend = () => {
      setListening(false);
      setStatusText(null);
      recRef.current = null;
      if (!userStoppedRef.current && !gotTranscriptRef.current && !hadErrorRef.current) {
        setError(
          `Dictation ended with no transcript (mic: ${permissionRef.current}, audio: ${
            audioStartedRef.current ? "captured" : "not started"
          }). Check browser/OS mic input, or use OS dictation (macOS Fn Fn).`
        );
      }
    };

    recRef.current = rec;
    setListening(true);
    setStatusText("Starting mic…");
    // Call start() synchronously inside the click handler to preserve browser user-gesture activation
    try {
      rec.start();
    } catch (err) {
      hadErrorRef.current = true;
      setError(`Could not start dictation: ${String(err)}`);
      setListening(false);
      setStatusText(null);
      recRef.current = null;
      return;
    }

    // Refresh permission & device diagnostics in the background without breaking user-gesture activation
    void queryMicrophonePermission().then((perm) => {
      permissionRef.current = perm;
      setPermission(perm);
    });
    void hasAudioInputDevice().then((hasMic) => {
      if (hasMic === false && !gotTranscriptRef.current) {
        hadErrorRef.current = true;
        setError(formatSpeechError("audio-capture", lang));
        try {
          rec.abort();
        } catch {
          // ignore
        }
        setListening(false);
        setStatusText(null);
      }
    });
  }, []);

  const toggle = useCallback(() => {
    if (listening) {
      stop();
    } else {
      start();
    }
  }, [listening, start, stop]);

  useEffect(() => {
    return () => {
      userStoppedRef.current = true;
      if (recRef.current) {
        try {
          recRef.current.abort();
        } catch {
          // ignore
        }
        recRef.current = null;
      }
    };
  }, []);

  return {
    supported,
    isSecure,
    permission,
    listening,
    statusText,
    error,
    start,
    stop,
    toggle,
  };
}
