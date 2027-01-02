import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { dictationErrorText, recordingLabel } from "../src/components/bubu/dictationText.ts";
import { captureErrorText, fitSize } from "../src/components/bubu/captureTab.ts";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const dictationPath = path.join(root, "src/components/bubu/useDictation.ts");
const capturePath = path.join(root, "src/components/bubu/captureTab.ts");
const dictationSource = fs.readFileSync(dictationPath, "utf8");
const captureSource = fs.readFileSync(capturePath, "utf8");

assert.equal(dictationErrorText("NotAllowedError"), "Microphone blocked");
assert.equal(dictationErrorText("NotFoundError"), "No microphone");
assert.equal(dictationErrorText("empty"), "No speech heard");
assert.equal(dictationErrorText(""), "Dictation stopped");
assert.equal(recordingLabel(65), "Listening… 1:05");

assert.deepEqual(fitSize(3000, 2000, 1600), { width: 1600, height: 1067 });
assert.deepEqual(fitSize(1600, 900, 1600), { width: 1600, height: 900 });
assert.deepEqual(fitSize(800, 600, 1600), { width: 800, height: 600 });
assert.deepEqual(fitSize(640, 480, 5000), { width: 640, height: 480 });
assert.deepEqual(fitSize(0, 0, 1600), { width: 0, height: 0 });
const scaled = fitSize(2560, 1440, 1600);
assert.equal(scaled.width, 1600);
assert.ok(Math.abs(scaled.width / scaled.height - 2560 / 1440) < 0.01, "aspect ratio kept");

assert.equal(captureErrorText({ name: "NotAllowedError" }), "Screenshot cancelled");
assert.equal(captureErrorText({ name: "AbortError" }), "Screenshot cancelled");
assert.equal(captureErrorText({ name: "NotSupportedError" }), "Screenshots aren't supported here");
assert.equal(captureErrorText(new Error("boom")), "Screenshot failed");
assert.equal(captureErrorText(null), "Screenshot failed");

// Speech goes to Whisper on this computer, never to the browser vendor's recogniser.
assert.match(dictationSource, /transcribeVoice\(/);
assert.doesNotMatch(dictationSource, /MAX_SECONDS|ReadableStream/);
assert.match(dictationSource, /active\.chunks\.push\(event\.data\)/);
assert.match(dictationSource, /recorder\.start\(1000\)/);
assert.match(dictationSource, /recorder\.onstop = [\s\S]*new Blob\(active\.chunks,[\s\S]*transcribeVoice\(body,/);
assert.match(dictationSource, /active\.stopping = true;\s*setWriting\(true\);\s*active\.recorder\.stop\(\);/);
assert.match(dictationSource, /recorder\.onerror = [\s\S]*setWriting\(false\);/);
assert.match(dictationSource, /window\.clearInterval\(timer\);\s*\}, \[listening\]\);/);
assert.doesNotMatch(dictationSource, /SpeechRecognition/);
assert.match(dictationSource, /getTracks\(\)\.forEach\(\(track\) => track\.stop\(\)\)/, "the microphone is released");

assert.match(captureSource, /getDisplayMedia\(/);
assert.match(captureSource, /preferCurrentTab: true/);
assert.match(captureSource, /selfBrowserSurface: "include"/);
assert.match(captureSource, /getTracks\(\)[\s\S]*?\.stop\(\)/, "capture must stop all tracks");
assert.match(captureSource, /maxWidth \?\? 1600/);
assert.match(captureSource, /quality \?\? 0\.85/);
assert.doesNotMatch(captureSource, /from\s+["']\.\.?\//, "capture module must not import local files");

console.log("BUBU-MEDIA dictation and screenshot acceptance: PASS");
