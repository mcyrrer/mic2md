// UI strings. Every key must exist in both languages (checked by the UI test).
export const STRINGS = {
  sv: {
    main_menu: "Huvudmeny", overview: "Översikt",
    record: "Spela in", recording_now: "Inspelning pågår", processing_now: "Bearbetar inspelning",
    switch_language: "English", mode_local: "Allt stannar på datorn",
    mode_cloud: "Texten skickas till molnet", loading: "Laddar…", retry: "Försök igen",
    close: "Stäng", cancel: "Avbryt", open: "Öppna",
    backend_ollama: "Ollama på den här datorn", backend_claude: "Claude (moln)",
    backend_copilot: "GitHub Copilot (moln)",
    error_title: "Något gick fel", error_offline: "Servern svarar inte. Kontrollera att mic2md web fortfarande körs i terminalen.",
    error_generic: "Servern svarade med ett fel ({status}).",
    auth_title: "Du är inte inloggad", auth_text: "Öppna sidan från terminalen med mic2md web. Då loggas webbläsaren in automatiskt.",
    not_found_title: "Sidan finns inte", session_not_found: "Inspelningen finns inte", to_overview: "Till översikten",
    recent: "Senaste inspelningar", empty_title: "Inga inspelningar än",
    empty_text: "Din första inspelning visas här när den är klar.", no_match: "Inga inspelningar matchar filtret.",
    filter_type: "Typ", all_types: "Alla typer", type_meeting: "Möte", type_meetings: "Möten", type_thoughts: "Tankar",
    filter_tag: "Tagg: {tag}", clear_filter: "Ta bort filtret", show_more: "Visa fler",
    private_title: "Enskilt samtal", untitled: "Namnlös inspelning",
    open_actions_one: "{n} öppen åtgärd", open_actions_other: "{n} öppna åtgärder",
    calendar_now: "Nu i kalendern", prepare: "Förbered inspelning",
    failed_polish: "Putsningen misslyckades. Originaltexten är sparad.", failed_summary: "Sammanfattningen misslyckades.",
    failed_tags: "Taggningen misslyckades.", failed_actions: "Åtgärderna kunde inte hämtas ur texten.",
    process_running: "Bearbetar texten…", process_unavailable: "Det går inte att köra om härifrån än. Använd mic2md summarize i terminalen.",
    process_failed: "Bearbetningen misslyckades igen.", process_done: "Texten är bearbetad.",
    minutes: "{n} min", hours: "{h} tim {m} min",
    consent_title: "Skicka känslig text till molnet?",
    consent_text: "Inspelningen är markerad som känslig. Hela texten skickas till {backend}. Ljudet skickas aldrig.",
    consent_yes: "Skicka texten den här gången", cloud_service: "en molntjänst",
    new_recording: "Ny inspelning", title: "Titel", title_from_calendar: "Hämtad från kalendern",
    participants: "Deltagare", participants_help: "Skilj namnen åt med komma. De hjälper till med stavningen.",
    calendar_choose: "Flera möten pågår. Vilket gäller det?", calendar_none: "Inget av dem",
    calendar_error: "Kalendern kunde inte läsas. Fyll i själv.",
    tags: "Taggar", tags_help: "Välj bland dina taggar eller skriv en ny. Fler kan föreslås efter inspelningen.",
    tags_full: "Högst åtta taggar. Ta bort en för att byta.", tags_suggestions: "Taggförslag",
    tag_new: "Ny tagg", tag_create: "Skapa ”{tag}”", tag_count_one: "{n} inspelning", tag_count_other: "{n} inspelningar",
    tag_remove: "Ta bort taggen {tag}", tag_added: "{tag} tillagd", tag_removed: "{tag} borttagen",
    language: "Språk", lang_sv: "Svenska", lang_en: "Engelska", microphone: "Mikrofon",
    default_mic: "Datorns standardmikrofon", mic_default_mark: "{name} (standard)", no_mic: "Ingen mikrofon hittades. Anslut en och ladda om sidan.",
    mic_error: "Listan med mikrofoner kunde inte hämtas. Standardmikrofonen används.",
    sensitive: "Känsligt möte, visa neutral titel i listor", sensitive_mark: "Känslig, neutral titel i listor",
    start: "Starta inspelning", starting: "Startar…", before_title: "Innan du startar",
    before_tell: "Tala om för deltagarna att mötet transkriberas.", before_saved: "Varje färdig mening sparas direkt. Ljudet sparas inte.",
    before_local: "Texten bearbetas på den här datorn.", before_cloud: "Texten skickas till {backend} när du stoppar.",
    already_recording: "En inspelning pågår redan, kanske i terminalen. Stoppa den först.",
    loading_model: "Laddar taligenkänningen…", stop: "Stoppa och sammanfatta", stopping: "Stoppar…",
    live_text: "Livetext", now: "nu", listening: "Lyssnar…", own_notes: "Egna anteckningar", new_note: "Ny anteckning",
    save_note: "Spara anteckning", note_failed: "Anteckningen sparades inte.", note_lost: "Anteckningen sparades inte: {text}",
    reconnecting: "Tappade kontakten med servern. Försöker igen…", stop_failed: "Det gick inte att stoppa.",
    processing_title: "Bearbetar inspelningen", step_last_words: "Transkriberar de sista orden",
    step_polish: "Putsar texten", step_tags: "Väljer taggar", step_actions: "Samlar beslut och åtgärder",
    step_summary: "Skriver sammanfattning", chars: "{n} tecken",
    status_waiting: "väntar", status_running: "pågår", status_done: "klart", status_failed: "misslyckades",
    status_cancelled: "avbrutet", status_skipped: "hoppades över",
    raw_saved: "Originaltexten är redan sparad. Du kan lämna sidan.",
    recording_failed: "Inspelningen avbröts", recording_failed_text: "Det som hann transkriberas är sparat.",
    recording_failed_empty: "Inget hann transkriberas.",
    unknown_error: "Okänt fel.", open_saved: "Öppna det som sparades", recording_done: "Inspelningen är klar.",
    recording_empty: "Inget tal hördes, så ingen inspelning sparades.",
    recording_gone: "Inspelningen pågår inte längre. Texten som hann sparas finns i översikten.",
    tab_summary: "Sammanfattning", tab_polished: "Putsad text", tab_original: "Originaltext", tab_notes: "Anteckningar",
    session: "Inspelning", session_tabs: "Delar av inspelningen",
    no_summary: "Ingen sammanfattning än.", not_polished: "Texten är inte putsad än. Se originaltexten.",
    no_original: "Originaltexten sparades inte för den här inspelningen.", no_notes: "Inga egna anteckningar.",
    empty_text_body: "Inspelningen innehåller ingen text.",
    original_help: "Exakt det som transkriberades. Osäkra ord är understrukna.", uncertain: "Osäkert ord",
    time_link: "Visa {time} i originaltexten", actions: "Åtgärder", decisions: "Beslut", no_owner: "Ingen ägare",
    owner_unconfirmed: "{owner} (ej bekräftad)", due: "senast {due}", action_done: "Klar:", action_open: "Öppen:",
  },
  en: {
    main_menu: "Main menu", overview: "Overview",
    record: "Record", recording_now: "Recording in progress", processing_now: "Processing recording",
    switch_language: "Svenska", mode_local: "Everything stays on this computer",
    mode_cloud: "Text is sent to the cloud", loading: "Loading…", retry: "Try again",
    close: "Close", cancel: "Cancel", open: "Open",
    backend_ollama: "Ollama on this computer", backend_claude: "Claude (cloud)",
    backend_copilot: "GitHub Copilot (cloud)",
    error_title: "Something went wrong", error_offline: "The server is not answering. Check that mic2md web is still running in the terminal.",
    error_generic: "The server answered with an error ({status}).",
    auth_title: "You are not signed in", auth_text: "Open this page from the terminal with mic2md web. That signs the browser in automatically.",
    not_found_title: "This page does not exist", session_not_found: "This recording does not exist", to_overview: "Go to the overview",
    recent: "Recent recordings", empty_title: "No recordings yet",
    empty_text: "Your first recording shows up here when it is done.", no_match: "No recordings match the filter.",
    filter_type: "Type", all_types: "All types", type_meeting: "Meeting", type_meetings: "Meetings", type_thoughts: "Thoughts",
    filter_tag: "Tag: {tag}", clear_filter: "Remove filter", show_more: "Show more",
    private_title: "Private session", untitled: "Untitled recording",
    open_actions_one: "{n} open action", open_actions_other: "{n} open actions",
    calendar_now: "In your calendar now", prepare: "Prepare recording",
    failed_polish: "Polishing failed. The original text is saved.", failed_summary: "The summary failed.",
    failed_tags: "Tagging failed.", failed_actions: "Actions could not be read from the text.",
    process_running: "Processing the text…", process_unavailable: "This can't be run again from here yet. Use mic2md summarize in the terminal.",
    process_failed: "Processing failed again.", process_done: "The text has been processed.",
    minutes: "{n} min", hours: "{h} h {m} min",
    consent_title: "Send sensitive text to the cloud?",
    consent_text: "This recording is marked as sensitive. The whole text is sent to {backend}. The audio is never sent.",
    consent_yes: "Send the text this time", cloud_service: "a cloud service",
    new_recording: "New recording", title: "Title", title_from_calendar: "From your calendar",
    participants: "Participants", participants_help: "Separate names with commas. They help with spelling.",
    calendar_choose: "Several meetings are in progress. Which one is it?", calendar_none: "None of them",
    calendar_error: "The calendar could not be read. Fill in the form yourself.",
    tags: "Tags", tags_help: "Pick from your tags or type a new one. More may be suggested after the recording.",
    tags_full: "Eight tags at most. Remove one to change.", tags_suggestions: "Tag suggestions",
    tag_new: "New tag", tag_create: "Create “{tag}”", tag_count_one: "{n} recording", tag_count_other: "{n} recordings",
    tag_remove: "Remove the tag {tag}", tag_added: "{tag} added", tag_removed: "{tag} removed",
    language: "Language", lang_sv: "Swedish", lang_en: "English", microphone: "Microphone",
    default_mic: "The computer's default microphone", mic_default_mark: "{name} (default)", no_mic: "No microphone found. Connect one and reload the page.",
    mic_error: "The list of microphones could not be loaded. The default one is used.",
    sensitive: "Sensitive meeting, show a neutral title in lists", sensitive_mark: "Sensitive, neutral title in lists",
    start: "Start recording", starting: "Starting…", before_title: "Before you start",
    before_tell: "Tell the participants that the meeting is transcribed.", before_saved: "Each finished sentence is saved at once. The audio is not saved.",
    before_local: "The text is processed on this computer.", before_cloud: "The text is sent to {backend} when you stop.",
    already_recording: "A recording is already in progress, maybe in the terminal. Stop it first.",
    loading_model: "Loading speech recognition…", stop: "Stop and summarize", stopping: "Stopping…",
    live_text: "Live text", now: "now", listening: "Listening…", own_notes: "Your notes", new_note: "New note",
    save_note: "Save note", note_failed: "The note was not saved.", note_lost: "The note was not saved: {text}",
    reconnecting: "Lost contact with the server. Trying again…", stop_failed: "The recording could not be stopped.",
    processing_title: "Processing the recording", step_last_words: "Transcribing the last words",
    step_polish: "Polishing the text", step_tags: "Choosing tags", step_actions: "Collecting decisions and actions",
    step_summary: "Writing the summary", chars: "{n} characters",
    status_waiting: "waiting", status_running: "in progress", status_done: "done", status_failed: "failed",
    status_cancelled: "cancelled", status_skipped: "skipped",
    raw_saved: "The original text is already saved. You can leave this page.",
    recording_failed: "The recording was interrupted", recording_failed_text: "Everything transcribed so far is saved.",
    recording_failed_empty: "Nothing was transcribed.",
    unknown_error: "Unknown error.", open_saved: "Open what was saved", recording_done: "The recording is ready.",
    recording_empty: "No speech was heard, so no recording was saved.",
    recording_gone: "The recording is no longer running. The text saved so far is in the overview.",
    tab_summary: "Summary", tab_polished: "Polished text", tab_original: "Original text", tab_notes: "Notes",
    session: "Recording", session_tabs: "Parts of the recording",
    no_summary: "No summary yet.", not_polished: "The text is not polished yet. See the original text.",
    no_original: "The original text was not saved for this recording.", no_notes: "No notes.",
    empty_text_body: "The recording has no text.",
    original_help: "Exactly what was transcribed. Uncertain words are underlined.", uncertain: "Uncertain word",
    time_link: "Show {time} in the original text", actions: "Actions", decisions: "Decisions", no_owner: "No owner",
    owner_unconfirmed: "{owner} (not confirmed)", due: "due {due}", action_done: "Done:", action_open: "Open:",
  },
};

const KEY = "mic2md.lang";
const known = (code) => (Object.hasOwn(STRINGS, code ?? "") ? code : null);

function stored() {
  try {
    return known(localStorage.getItem(KEY));
  } catch {
    return null; // storage can be blocked
  }
}

function fromBrowser() {
  for (const tag of navigator.languages ?? [navigator.language]) {
    const code = known(tag?.slice(0, 2).toLowerCase());
    if (code) return code;
  }
  return "en";
}

export const hasStoredLanguage = () => stored() !== null;
export let lang = stored() ?? fromBrowser();

/** Change language; `remember` is for a choice the user made here. */
export function setLanguage(code, { remember = true } = {}) {
  lang = known(code) ?? lang;
  document.documentElement.lang = lang;
  if (!remember) return;
  try {
    localStorage.setItem(KEY, lang);
  } catch {
    // the choice then lasts until the page is closed
  }
}

/** The string for `key`, with `{name}` replaced. Unknown keys come back as they are. */
export function t(key, vars = {}) {
  const text = STRINGS[lang][key] ?? key;
  return text.replace(/\{(\w+)\}/g, (whole, name) => vars[name] ?? whole);
}

/** `key_one` or `key_other` depending on `n`. */
export const plural = (key, n) => t(`${key}_${n === 1 ? "one" : "other"}`, { n });
