import { useCallback, useEffect, useRef, useState } from "react";

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionResultListLike {
  length: number;
  [index: number]: SpeechRecognitionResultLike;
}

interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: SpeechRecognitionResultListLike;
}

interface SpeechRecognitionErrorEventLike {
  error: string;
}

interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onstart: (() => void) | null;
  onend: (() => void) | null;
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

function joinTranscript(base: string, addition: string): string {
  const b = base.trimEnd();
  const a = addition.trimStart();
  if (!b) return a;
  if (!a) return b;
  return `${b} ${a}`;
}

export interface UseSpeechDictationOptions {
  getBaseText: () => string;
  onTextChange: (nextText: string) => void;
}

export function useSpeechDictation({ getBaseText, onTextChange }: UseSpeechDictationOptions) {
  const supported = getSpeechRecognitionCtor() !== null;
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const recRef = useRef<SpeechRecognitionLike | null>(null);
  const baseTextRef = useRef("");
  const finalChunkRef = useRef("");
  const onTextChangeRef = useRef(onTextChange);
  onTextChangeRef.current = onTextChange;
  const getBaseTextRef = useRef(getBaseText);
  getBaseTextRef.current = getBaseText;

  const stop = useCallback(() => {
    const rec = recRef.current;
    if (rec) {
      try {
        rec.stop();
      } catch {
        // ignore if already stopped
      }
    }
    setListening(false);
  }, []);

  const start = useCallback(() => {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setError("Speech dictation is not supported in this browser.");
      return;
    }
    if (recRef.current) {
      try {
        recRef.current.abort();
      } catch {
        // ignore
      }
    }
    setError(null);
    baseTextRef.current = getBaseTextRef.current();
    finalChunkRef.current = "";

    const rec = new Ctor();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = typeof navigator !== "undefined" && navigator.language ? navigator.language : "en-US";

    rec.onstart = () => {
      setListening(true);
    };

    rec.onresult = (ev) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const res = ev.results[i];
        const piece = res[0]?.transcript || "";
        if (res.isFinal) {
          finalChunkRef.current = joinTranscript(finalChunkRef.current, piece);
        } else {
          interim += piece;
        }
      }
      const combinedSpeech = joinTranscript(finalChunkRef.current, interim);
      onTextChangeRef.current(joinTranscript(baseTextRef.current, combinedSpeech));
    };

    rec.onerror = (ev) => {
      if (ev.error === "aborted" || ev.error === "no-speech") {
        return;
      }
      if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
        setError("Microphone permission denied.");
      } else {
        setError(`Dictation error: ${ev.error}`);
      }
      setListening(false);
    };

    rec.onend = () => {
      setListening(false);
      recRef.current = null;
    };

    recRef.current = rec;
    try {
      rec.start();
    } catch (err) {
      setError(`Could not start dictation: ${String(err)}`);
      setListening(false);
      recRef.current = null;
    }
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

  return { supported, listening, error, start, stop, toggle };
}
