import { useCallback, useEffect, useRef, useState } from "react";

import { getVoiceStatus, prepareVoice, transcribeVoice } from "../../api/chatTools";
import { dictationErrorText, recordingLabel } from "./dictationText";

export type DictationState = { supported: boolean; listening: boolean; writing: boolean; interim: string; error: string | null };

type Recording = {
  recorder: MediaRecorder | null; stream: MediaStream | null; discard: boolean; stopping: boolean;
  abort: AbortController; chunks: Blob[];
};

/** Speech to text on this computer: record, stop, and the text arrives. The audio never leaves the machine. */
export function useDictation(options: { onFinal(text: string): void }): DictationState & { start(): void; stop(): void; toggle(): void } {
  const onFinalRef = useRef(options.onFinal);
  onFinalRef.current = options.onFinal;
  const recording = useRef<Recording | null>(null);
  const upload = useRef<AbortController | null>(null);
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
      upload.current?.abort();
      if (active) {
        active.discard = true;
        active.abort.abort();
        if (active.recorder?.state === "recording") active.recorder.stop();
        active.stream?.getTracks().forEach((track) => track.stop());
      }
    };
  }, []);

  const stop = useCallback(() => {
    const active = recording.current;
    if (!active || active.stopping) return;
    setSeconds(null);
    if (!active.recorder) {
      recording.current = null;
      active.discard = true;
    } else if (active.recorder.state === "recording") {
      active.stopping = true;
      setWriting(true);
      active.recorder.stop();
    }
  }, []);

  const start = useCallback(() => {
    if (recording.current) return;
    if (upload.current) return;
    const active: Recording = { recorder: null, stream: null, discard: false, stopping: false, abort: new AbortController(), chunks: [] };
    recording.current = active;
    setError(null);
    setSeconds(0);
    void prepareVoice().catch(() => {}); // the speech model loads while the user speaks
    navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }).then((stream) => {
      const release = () => stream.getTracks().forEach((track) => track.stop());
      if (active.discard || !mounted.current) { release(); return; }
      active.stream = stream;
      const recorder = new MediaRecorder(stream);
      active.recorder = recorder;
      recorder.ondataavailable = (event) => {
        if (!active.discard && event.data.size) active.chunks.push(event.data);
      };
      recorder.onerror = () => {
        active.discard = true;
        active.abort.abort();
        if (recording.current === active) {
          recording.current = null;
          setSeconds(null);
          setWriting(false);
          setError(dictationErrorText(""));
        }
        if (recorder.state === "recording") recorder.stop();
        release();
      };
      recorder.onstop = () => {
        release();
        if (active.discard || recording.current !== active || !mounted.current) return;
        recording.current = null;
        setSeconds(null);
        upload.current = active.abort;
        setWriting(true);
        const body = new Blob(active.chunks, { type: recorder.mimeType });
        active.chunks = [];
        void transcribeVoice(body, active.abort.signal)
          .then(({ text }) => {
            if (!mounted.current || active.abort.signal.aborted) return;
            if (text.trim()) onFinalRef.current(text.trim());
            else setError(dictationErrorText("empty"));
          })
          .catch((caught: unknown) => {
            if (mounted.current && !active.abort.signal.aborted) {
              setError(caught instanceof Error ? caught.message : dictationErrorText(""));
            }
          })
          .finally(() => {
            if (upload.current !== active.abort) return;
            upload.current = null;
            if (mounted.current) setWriting(false);
          });
      };
      recorder.start(1000);
    }).catch((caught: unknown) => {
      if (recording.current !== active) return;
      recording.current = null;
      active.stream?.getTracks().forEach((track) => track.stop());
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
      setSeconds(elapsed);
    }, 500);
    return () => window.clearInterval(timer);
  }, [listening]);

  const toggle = useCallback(() => { if (recording.current) stop(); else start(); }, [start, stop]);
  const interim = listening ? recordingLabel(seconds) : writing ? "Writing what you said…" : "";
  return { supported: available, listening, writing, interim, error, start, stop, toggle };
}
