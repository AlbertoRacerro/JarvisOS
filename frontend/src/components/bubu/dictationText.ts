export function dictationErrorText(name: string): string {
  switch (name) {
    case "NotAllowedError":
    case "SecurityError":
      return "Microphone blocked";
    case "NotFoundError":
    case "NotReadableError":
      return "No microphone";
    case "empty":
      return "No speech heard";
    default:
      return "Dictation stopped";
  }
}

export function recordingLabel(seconds: number): string {
  return `Listening… ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
