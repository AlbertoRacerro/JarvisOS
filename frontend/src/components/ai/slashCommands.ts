/** Commands written in the message box. `/compact` is a message Jarvis understands; the others act on this page. */
export type SlashCommand = Readonly<{ name: string; help: string; acts: "message" | "new" | "stop" | "answer" }>;

export const SLASH_COMMANDS: readonly SlashCommand[] = [
  { name: "/compact", help: "Riassume la conversazione e libera la memoria del modello. Puoi aggiungere cosa tenere.", acts: "message" },
  { name: "/nuova", help: "Apre una nuova conversazione", acts: "new" },
  { name: "/rispondi", help: "Smette di ragionare e risponde con quello che ha", acts: "answer" },
  { name: "/ferma", help: "Ferma la risposta in corso", acts: "stop" },
];

/** The commands that begin like what is being written; none once the command is finished and its words begin. */
export function matchingCommands(text: string): readonly SlashCommand[] {
  const typed = text.toLowerCase();
  return /^\/[a-z]*$/.test(typed) ? SLASH_COMMANDS.filter((command) => command.name.startsWith(typed)) : [];
}

/** The command a finished message is, or null when it is an ordinary message. */
export function commandOf(text: string): SlashCommand | null {
  const word = text.trim().split(/\s/, 1)[0].toLowerCase();
  const found = SLASH_COMMANDS.find((command) => command.name === (word === "/compress" ? "/compact" : word));
  return found && (found.acts === "message" || text.trim().toLowerCase() === found.name) ? found : null;
}
