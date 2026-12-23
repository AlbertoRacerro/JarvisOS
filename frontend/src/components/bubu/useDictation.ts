import { useCallback, useEffect, useRef, useState } from "react";

import { getVoiceStatus, prepareVoice, transcribeVoice } from "../../api/chatTools";
import { dictationErrorText, recordingLabel } from "./dictationText";

export type DictationState = { supported: boolean; listening: boolean; writing: boolean; interim: string; error: string | null };

const MAX_SECONDS = 600;

type Recording = { recorder: MediaRecorder | null; stream: MediaStream | null; discard: boolean };

/** Speech to text on this computer: record, stop, and the text arrives. The audio never leaves the machine. */
export function useDictation(options: { onFinal(text: string): void }): DictationState & { start(): void; stop(): void; toggle(): void } {
  const onFinalRef = useRef(options.onFinal);
  onFinalRef.current = options.onFinal;
  const recording = useRef<Recording | null>(null);
  const mounted = useRef(true);
  const [available, setAvailable] = useState(false);
  const [seconds, setSeconds] = useState<number | null>(null);
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const listening = seconds !== null;

  useEffect(() => {
    mounted.current = true;
    if (typeof navigator !== "undefined" && navigator.mediaDevices && typeof MediaRecorder !== "undefined") {
      void getVoiceStatus().then((status) => { if (mounted.current) setAvailable(status.state !== "unavailable"); }).catch(() => {});
    }
    return () => {
      mounted.current = false;
      const active = recording.current;
      recording.current = null;
      if (!active) return;
      active.discard = true;
      if (active.recorder?.state === "recording") active.recorder.stop();
      active.stream?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  const stop = useCallback(() => {
    const active = recording.current;
    if (!active) return;
    recording.current = null;
    setSeconds(null);
    if (active.recorder?.state === "recording") active.recorder.stop();
    else active.discard = true; // stopped before the microphone was granted
  }, []);

  const start = useCallback(() => {
    if (recording.current) return;
    const active: Recording = { recorder: null, stream: null, discard: false };
    recording.current = active;
    setError(null);
    setSeconds(0);
    void prepareVoice().catch(() => {}); // the speech model loads while the user speaks
    navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }).then((stream) => {
      const release = () => stream.getTracks().forEach((track) => track.stop());
      if (active.discard || !mounted.current) { release(); return; }
      const recorder = new MediaRecorder(stream);
      const chunks: Blob[] = [];
      active.stream = stream;
      active.recorder = recorder;
      recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
      recorder.onstop = () => {
        release();
        if (active.discard || !mounted.current) return;
        setWriting(true);
        transcribeVoice(new Blob(chunks, { type: recorder.mimeType }))
          .then(({ text }) => { if (!mounted.current) return; if (text.trim()) onFinalRef.current(text.trim()); else setError(dictationErrorText("empty")); })
          .catch((caught: unknown) => { if (mounted.current) setError(caught instanceof Error ? caught.message : dictationErrorText("")); })
          .finally(() => { if (mounted.current) setWriting(false); });
      };
      recorder.start();
    }).catch((caught: unknown) => {
      if (recording.current === active) recording.current = null;
      if (!mounted.current) return;
      setSeconds(null);
      setError(dictationErrorText((caught as { name?: string } | null)?.name ?? ""));
    });
  }, []);

  useEffect(() => {
    if (!listening) return;
    const began = Date.now();
    const timer = window.setInterval(() => {
      const elapsed = Math.floor((Date.now() - began) / 1000);
      if (elapsed >= MAX_SECONDS) stop(); else setSeconds(elapsed);
    }, 500);
    return () => window.clearInterval(timer);
  }, [listening, stop]);

  const toggle = useCallback(() => { if (recording.current) stop(); else start(); }, [start, stop]);
  const interim = listening ? recordingLabel(seconds) : writing ? "Writing what you said…" : "";
  return { supported: available, listening, writing, interim, error, start, stop, toggle };
}
