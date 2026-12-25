// UI strings. Every key must exist in both languages (checked by the UI test).
export const STRINGS = {
  sv: {
    main_menu: "Huvudmeny", overview: "Översikt",
    record: "Spela in", recording_now: "Inspelning pågår", processing_now: "Bearbetar inspelning",
    switch_language: "English", mode_local: "Allt stannar på datorn",
    mode_cloud: "Texten skickas till molnet", loading: "Laddar…", retry: "Försök igen",
    close: "Stäng", cancel: "Avbryt", open: "Öppna",
    error_title: "Något gick fel", error_offline: "Servern svarar inte. Kontrollera att mic2md web fortfarande körs i terminalen.",
    error_generic: "Servern svarade med ett fel ({status}).",
    auth_title: "Du är inte inloggad", auth_text: "Webbläsaren loggas ut när servern startas om. Kör mic2md web i terminalen igen, så öppnas sidan inloggad. Det går också medan servern är igång.",
    not_found_title: "Sidan finns inte", session_not_found: "Inspelningen finns inte", to_overview: "Till översikten",
    recent: "Senaste inspelningar", empty_title: "Inga inspelningar än",
    empty_text: "Din första inspelning visas här när den är klar.", no_match: "Inga inspelningar matchar filtret.",
    all_types: "Alla typer", type_meeting: "Möte", type_meetings: "Möten", type_thoughts: "Tankar",
    filter_tag: "Tagg: {tag}", clear_filter: "Ta bort filtret", show_more: "Visa fler",
    private_title: "Enskilt samtal", untitled: "Namnlös inspelning",
    open_actions_one: "{n} öppen åtgärd", open_actions_other: "{n} öppna åtgärder",
    calendar_now: "Nu i kalendern", prepare: "Förbered inspelning",
    failed_polish: "Putsningen misslyckades. Originaltexten är sparad.", failed_summary: "Sammanfattningen misslyckades.",
    failed_tags: "Taggningen misslyckades.", failed_actions: "Åtgärderna kunde inte hämtas ur texten.",
    process_running: "Bearbetar texten…", 
    minutes: "{n} min", hours: "{h} tim {m} min",
    consent_title: "Skicka känslig text till molnet?",
    consent_text: "Inspelningen är markerad som känslig. Hela texten skickas till {backend}. Ljudet skickas aldrig.",
    consent_yes: "Skicka texten den här gången", 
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
    before_local: "Texten bearbetas på den här datorn.", 
    loading_model: "Laddar taligenkänningen…", stop: "Stoppa och sammanfatta", stopping: "Stoppar…",
    live_text: "Livetext", now: "nu", listening: "Lyssnar…", own_notes: "Egna anteckningar", new_note: "Ny anteckning",
    save_note: "Spara anteckning", note_failed: "Anteckningen sparades inte.", 
    reconnecting: "Tappade kontakten med servern. Försöker igen…", 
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
    backend_ollama_local: "Ollama på den här datorn",
    backend_ollama: "Ollama",
    backend_claude: "Claude (moln)",
    backend_copilot: "GitHub Copilot (moln)",
    cloud_service: "en molntjänst",
    filter_type: "Typ",
    mode_unknown: "Okänt om texten lämnar datorn",
    before_cloud: "Texten skickas till {backend} när du stoppar.",
    status_unknown: "Det går inte att läsa om texten lämnar datorn. Inget skickas förrän det går. Försök igen.",
    status_check: "Texten skickas till molnet. Läs raden om det och starta igen om det är rätt.",
    consent_plain: "Spela in utan AI",
    consent_plain_help: "Utan AI sparas bara originaltexten, utan putsning och sammanfattning.",
    process_done: "Texten är bearbetad.",
    process_failed: "Bearbetningen misslyckades.",
    process_cancelled: "Bearbetningen avbröts.",
    process_lost: "Servern har startats om, så bearbetningen avbröts. Försök igen.",
    process_unavailable: "Det går inte att köra om härifrån än. Använd mic2md summarize i terminalen.",
    stop_failed: "Det gick inte att stoppa.",
    kept_title: "Anteckning som inte är sparad",
    kept_add: "Lägg till i inspelningen",
    kept_copy: "Kopiera",
    kept_discard: "Ta bort",
    kept_copied: "Kopierad.",
    kept_select: "Texten är markerad. Kopiera den med tangentbordet.",
    note_add_unavailable: "Den kan inte läggas till härifrån än. Kopiera texten så att du har den kvar.",
    duplicate: "Två filer heter {id}.md, så ingen av dem kan öppnas här. Ta bort eller byt namn på en av dem.",
    duplicate_title: "Två inspelningar har samma namn",
    error_unauthorized: "Du är inte inloggad. Kör mic2md web i terminalen igen.",
    error_forbidden: "Servern tillåter inte det här.",
    error_not_found: "Det finns inte längre.",
    error_method_not_allowed: "Servern stöder inte det här.",
    error_conflict: "Något har ändrats under tiden. Ladda om sidan och försök igen.",
    error_already_recording: "En inspelning pågår redan, kanske i terminalen. Stoppa den först.",
    error_not_recording: "Ingen inspelning pågår längre.",
    error_cloud_consent_required: "Texten är känslig och får inte skickas till molnet utan ditt ja.",
    error_cloud_changed: "Det har ändrats om texten lämnar datorn. Läs raden om det och försök igen om det är rätt.",
    error_duplicate_id: "Två filer har samma namn. Ta bort eller byt namn på en av dem.",
    error_invalid: "Servern godtog inte uppgifterna. Kontrollera dem och försök igen.",
    error_internal: "Något gick fel i servern. Se terminalen där mic2md web körs.",
  },
  en: {
    main_menu: "Main menu", overview: "Overview",
    record: "Record", recording_now: "Recording in progress", processing_now: "Processing recording",
    switch_language: "Svenska", mode_local: "Everything stays on this computer",
    mode_cloud: "Text is sent to the cloud", loading: "Loading…", retry: "Try again",
    close: "Close", cancel: "Cancel", open: "Open",
    error_title: "Something went wrong", error_offline: "The server is not answering. Check that mic2md web is still running in the terminal.",
    error_generic: "The server answered with an error ({status}).",
    auth_title: "You are not signed in", auth_text: "The browser is signed out when the server restarts. Run mic2md web in the terminal again to open the page signed in. It also works while the server is running.",
    not_found_title: "This page does not exist", session_not_found: "This recording does not exist", to_overview: "Go to the overview",
    recent: "Recent recordings", empty_title: "No recordings yet",
    empty_text: "Your first recording shows up here when it is done.", no_match: "No recordings match the filter.",
    all_types: "All types", type_meeting: "Meeting", type_meetings: "Meetings", type_thoughts: "Thoughts",
    filter_tag: "Tag: {tag}", clear_filter: "Remove filter", show_more: "Show more",
    private_title: "Private session", untitled: "Untitled recording",
    open_actions_one: "{n} open action", open_actions_other: "{n} open actions",
    calendar_now: "In your calendar now", prepare: "Prepare recording",
    failed_polish: "Polishing failed. The original text is saved.", failed_summary: "The summary failed.",
    failed_tags: "Tagging failed.", failed_actions: "Actions could not be read from the text.",
    process_running: "Processing the text…", 
    minutes: "{n} min", hours: "{h} h {m} min",
    consent_title: "Send sensitive text to the cloud?",
    consent_text: "This recording is marked as sensitive. The whole text is sent to {backend}. The audio is never sent.",
    consent_yes: "Send the text this time", 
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
    before_local: "The text is processed on this computer.", 
    loading_model: "Loading speech recognition…", stop: "Stop and summarize", stopping: "Stopping…",
    live_text: "Live text", now: "now", listening: "Listening…", own_notes: "Your notes", new_note: "New note",
    save_note: "Save note", note_failed: "The note was not saved.", 
    reconnecting: "Lost contact with the server. Trying again…", 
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
    backend_ollama_local: "Ollama on this computer",
    backend_ollama: "Ollama",
    backend_claude: "Claude (cloud)",
    backend_copilot: "GitHub Copilot (cloud)",
    cloud_service: "a cloud service",
    filter_type: "Type",
    mode_unknown: "Unknown if text leaves this computer",
    before_cloud: "The text is sent to {backend} when you stop.",
    status_unknown: "It can't be read whether the text leaves this computer. Nothing is sent until it can. Try again.",
    status_check: "The text is sent to the cloud. Read the line about it, and start again if that is right.",
    consent_plain: "Record without AI",
    consent_plain_help: "Without AI only the original text is saved, with no polishing or summary.",
    process_done: "The text has been processed.",
    process_failed: "Processing failed.",
    process_cancelled: "Processing was cancelled.",
    process_lost: "The server was restarted, so processing stopped. Try again.",
    process_unavailable: "This can't be run again from here yet. Use mic2md summarize in the terminal.",
    stop_failed: "The recording could not be stopped.",
    kept_title: "Note that is not saved",
    kept_add: "Add to the recording",
    kept_copy: "Copy",
    kept_discard: "Discard",
    kept_copied: "Copied.",
    kept_select: "The text is selected. Copy it with the keyboard.",
    note_add_unavailable: "It can't be added from here yet. Copy the text to keep it.",
    duplicate: "Two files are named {id}.md, so neither can be opened here. Delete or rename one of them.",
    duplicate_title: "Two recordings have the same name",
    error_unauthorized: "You are not signed in. Run mic2md web in the terminal again.",
    error_forbidden: "The server does not allow this.",
    error_not_found: "It no longer exists.",
    error_method_not_allowed: "The server does not support this.",
    error_conflict: "Something changed in the meantime. Reload the page and try again.",
    error_already_recording: "A recording is already in progress, maybe in the terminal. Stop it first.",
    error_not_recording: "No recording is in progress any more.",
    error_cloud_consent_required: "The text is sensitive and may not be sent to the cloud without your yes.",
    error_cloud_changed: "Whether the text leaves this computer has changed. Read the line about it, and try again if that is right.",
    error_duplicate_id: "Two files have the same name. Delete or rename one of them.",
    error_invalid: "The server did not accept this. Check what you entered and try again.",
    error_internal: "Something went wrong in the server. See the terminal where mic2md web runs.",
  },
};

const KEY = "mic2md.lang";
const language = (code) => (Object.hasOwn(STRINGS, code ?? "") ? code : null);

function stored() {
  try {
    return language(localStorage.getItem(KEY));
  } catch {
    return null; // storage can be blocked
  }
}

function fromBrowser() {
  for (const tag of navigator.languages ?? [navigator.language]) {
    const code = language(tag?.slice(0, 2).toLowerCase());
    if (code) return code;
  }
  return "en";
}

export const hasStoredLanguage = () => stored() !== null;
export let lang = stored() ?? fromBrowser();

/** Change language; `remember` is for a choice the user made here. */
export function setLanguage(code, { remember = true } = {}) {
  lang = language(code) ?? lang;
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

/** The string for `key`, or null if there is none. */
export const known = (key) => (Object.hasOwn(STRINGS[lang], key) ? t(key) : null);

/** `key_one` or `key_other` depending on `n`. */
export const plural = (key, n) => t(`${key}_${n === 1 ? "one" : "other"}`, { n });
