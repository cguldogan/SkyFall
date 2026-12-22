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
export type DictationEngine = "local_whisper" | "web_speech" | "none";

export function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export function canUseMediaRecorder(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof navigator !== "undefined" &&
    typeof navigator.mediaDevices?.getUserMedia === "function" &&
    typeof window.MediaRecorder === "function"
  );
}

export function pickRecorderMimeType(): string | undefined {
  if (typeof window === "undefined" || typeof window.MediaRecorder?.isTypeSupported !== "function") {
    return undefined;
  }
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
  ];
  for (const mime of candidates) {
    if (window.MediaRecorder.isTypeSupported(mime)) return mime;
  }
  return undefined;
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
    case "NotAllowedError":
      return "Microphone permission denied. Allow mic for this site and check OS Privacy -> Microphone.";
    case "no-speech":
      return "No speech detected — check your active microphone input and speak clearly.";
    case "audio-capture":
    case "NotFoundError":
      return "No working microphone found or mic is busy.";
    case "network":
      return "Browser speech service unreachable (network error). Non-Google Chromium forks (Brave/Arc/etc.) block Web Speech — configure local Whisper STT or use Chrome/Safari.";
    case "language-not-supported":
      return `Browser speech recognition does not support language '${lang}'.`;
    default:
      return `Dictation error: ${code}`;
  }
}

export interface UseSpeechDictationOptions {
  getBaseText: () => string;
  onTextChange: (nextText: string) => void;
  localSttAvailable?: boolean;
}

export function useSpeechDictation({
  getBaseText,
  onTextChange,
  localSttAvailable = false,
}: UseSpeechDictationOptions) {
  const canLocal = Boolean(localSttAvailable && canUseMediaRecorder());
  const canWebSpeech = getSpeechRecognitionCtor() !== null;
  const engine: DictationEngine = canLocal ? "local_whisper" : canWebSpeech ? "web_speech" : "none";
  const supported = engine !== "none";
  const isSecure = typeof window === "undefined" ? true : window.isSecureContext !== false;

  const [listening, setListening] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [audioLevel, setAudioLevel] = useState(0);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [permission, setPermission] = useState<MicPermissionState>("unknown");

  // Web Speech refs
  const recRef = useRef<SpeechRecognitionLike | null>(null);
  const userStoppedRef = useRef(false);
  const audioStartedRef = useRef(false);
  const gotTranscriptRef = useRef(false);
  const hadErrorRef = useRef(false);

  // Local MediaRecorder + live AudioContext meter refs
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const mediaChunksRef = useRef<Blob[]>([]);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const meterRafRef = useRef<number | null>(null);
  const stopPromiseResolveRef = useRef<((val: string | null) => void) | null>(null);

  const baseTextRef = useRef("");
  const permissionRef = useRef<MicPermissionState>("unknown");
  const onTextChangeRef = useRef(onTextChange);
  onTextChangeRef.current = onTextChange;
  const getBaseTextRef = useRef(getBaseText);
  getBaseTextRef.current = getBaseText;

  // Monitor microphone permission state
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

  const cleanupAudioMeter = useCallback(() => {
    if (meterRafRef.current !== null) {
      window.cancelAnimationFrame(meterRafRef.current);
      meterRafRef.current = null;
    }
    if (audioCtxRef.current) {
      try {
        void audioCtxRef.current.close();
      } catch {
        // ignore
      }
      audioCtxRef.current = null;
    }
    setAudioLevel(0);
  }, []);

  const cleanupMediaStream = useCallback(() => {
    cleanupAudioMeter();
    if (mediaStreamRef.current) {
      for (const track of mediaStreamRef.current.getTracks()) {
        try {
          track.stop();
        } catch {
          // ignore
        }
      }
      mediaStreamRef.current = null;
    }
  }, [cleanupAudioMeter]);

  const startLocalWhisper = useCallback(async () => {
    if (typeof window !== "undefined" && window.isSecureContext === false) {
      setError(
        "Voice dictation requires a Secure Context (open via http://127.0.0.1:8490, localhost, or https://)."
      );
      return;
    }
    if (permissionRef.current === "denied") {
      setError(formatSpeechError("not-allowed", ""));
      return;
    }

    setError(null);
    setStatusText("Opening microphone…");
    baseTextRef.current = getBaseTextRef.current();
    mediaChunksRef.current = [];

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      const errName = (err as { name?: string })?.name || String(err);
      setStatusText(null);
      setError(formatSpeechError(errName, ""));
      return;
    }

    mediaStreamRef.current = stream;
    permissionRef.current = "granted";
    setPermission("granted");

    // Wire live AudioContext level meter when available so user sees mic input reacting immediately
    const AudioCtx =
      typeof window !== "undefined"
        ? (window.AudioContext ||
            (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext)
        : undefined;
    if (AudioCtx) {
      try {
        const ctx = new AudioCtx();
        const source = ctx.createMediaStreamSource(stream);
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 256;
        source.connect(analyser);
        const buf = new Uint8Array(analyser.frequencyBinCount);
        audioCtxRef.current = ctx;

        const tick = () => {
          if (!audioCtxRef.current) return;
          analyser.getByteTimeDomainData(buf);
          let sumSq = 0;
          for (let i = 0; i < buf.length; i++) {
            const norm = (buf[i] - 128) / 128;
            sumSq += norm * norm;
          }
          const rms = Math.sqrt(sumSq / buf.length);
          setAudioLevel(Math.min(100, Math.round(rms * 320)));
          meterRafRef.current = window.requestAnimationFrame(tick);
        };
        meterRafRef.current = window.requestAnimationFrame(tick);
      } catch {
        // AudioContext optional; MediaRecorder still works without live meter
      }
    }

    const mimeType = pickRecorderMimeType();
    let recorder: MediaRecorder;
    try {
      recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
    } catch (err) {
      cleanupMediaStream();
      setStatusText(null);
      setError(`Could not initialize audio recorder: ${String(err)}`);
      return;
    }

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) {
        mediaChunksRef.current.push(ev.data);
      }
    };

    recorder.onstop = async () => {
      const chunks = mediaChunksRef.current;
      mediaChunksRef.current = [];
      const blobType = recorder.mimeType || mimeType || "audio/webm";
      mediaRecorderRef.current = null;
      cleanupMediaStream();
      setListening(false);

      const blob = new Blob(chunks, { type: blobType });
      if (blob.size === 0) {
        setStatusText(null);
        setError("No audio captured — check your active microphone input.");
        stopPromiseResolveRef.current?.(null);
        stopPromiseResolveRef.current = null;
        return;
      }

      setTranscribing(true);
      setStatusText("Transcribing locally (Whisper)…");
      try {
        const res = await fetch("/api/v1/stt/transcribe?lang=auto", {
          method: "POST",
          headers: { "Content-Type": blobType },
          body: blob,
        });
        if (!res.ok) {
          const detail = await res.text().catch(() => `HTTP ${res.status}`);
          setError(`Local transcription failed: ${detail.slice(0, 180)}`);
          stopPromiseResolveRef.current?.(null);
          return;
        }
        const data = (await res.json()) as { text?: string; duration_ms?: number };
        const spoken = (data.text || "").trim();
        if (!spoken) {
          setError("No speech detected in recording — check your active OS microphone input.");
          stopPromiseResolveRef.current?.(null);
          return;
        }
        const combined = joinTranscript(baseTextRef.current, spoken);
        onTextChangeRef.current(combined);
        stopPromiseResolveRef.current?.(combined);
      } catch (err) {
        setError(`Transcription request error: ${String(err)}`);
        stopPromiseResolveRef.current?.(null);
      } finally {
        setTranscribing(false);
        setStatusText(null);
        stopPromiseResolveRef.current = null;
      }
    };

    mediaRecorderRef.current = recorder;
    recorder.start(250);
    setListening(true);
    setStatusText("Recording (local Whisper) — speak now, click Stop when done");
  }, [cleanupMediaStream]);

  const startWebSpeech = useCallback(() => {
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

  const stop = useCallback((): Promise<string | null> => {
    userStoppedRef.current = true;
    const mr = mediaRecorderRef.current;
    if (mr && mr.state !== "inactive") {
      return new Promise<string | null>((resolve) => {
        stopPromiseResolveRef.current = resolve;
        try {
          mr.stop();
        } catch {
          cleanupMediaStream();
          setListening(false);
          setStatusText(null);
          stopPromiseResolveRef.current = null;
          resolve(null);
        }
      });
    }

    const rec = recRef.current;
    if (rec) {
      try {
        rec.stop();
      } catch {
        // ignore
      }
    }
    setListening(false);
    setStatusText(null);
    return Promise.resolve(getBaseTextRef.current());
  }, [cleanupMediaStream]);

  const start = useCallback(() => {
    if (engine === "local_whisper") {
      void startLocalWhisper();
    } else if (engine === "web_speech") {
      startWebSpeech();
    } else {
      setError("Voice dictation is unavailable in this browser.");
    }
  }, [engine, startLocalWhisper, startWebSpeech]);

  const toggle = useCallback(() => {
    if (transcribing) return;
    if (listening) {
      void stop();
    } else {
      start();
    }
  }, [listening, transcribing, start, stop]);

  useEffect(() => {
    return () => {
      userStoppedRef.current = true;
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        try {
          mediaRecorderRef.current.onstop = null;
          mediaRecorderRef.current.stop();
        } catch {
          // ignore
        }
      }
      cleanupMediaStream();
      if (recRef.current) {
        try {
          recRef.current.abort();
        } catch {
          // ignore
        }
        recRef.current = null;
      }
    };
  }, [cleanupMediaStream]);

  return {
    supported,
    engine,
    isSecure,
    permission,
    listening,
    transcribing,
    audioLevel,
    statusText,
    error,
    start,
    stop,
    toggle,
  };
}
