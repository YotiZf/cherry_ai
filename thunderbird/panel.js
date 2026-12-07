const el = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const tabId = Number(params.get("tab"));
const composing = params.get("mode") === "compose";
const translatingSelection = params.get("mode") === "selection";
const messageId = Number(params.get("message"));
const standalone = params.get("mode") === "translator";
const languages = {
    "auto": "Auto-detect",
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "pt-BR": "Portuguese (Brazil)",
    "el": "Greek",
    "eo": "Esperanto",
    "ru": "Russian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese (Simplified)",
    "zh-TW": "Chinese (Traditional)",
    "ar": "Arabic",
    "hi": "Hindi",
    "nl": "Dutch",
    "pl": "Polish",
    "tr": "Turkish",
    "sv": "Swedish",
    "da": "Danish",
    "no": "Norwegian",
    "fi": "Finnish",
    "cs": "Czech",
    "hu": "Hungarian",
    "ro": "Romanian",
    "bg": "Bulgarian",
    "hr": "Croatian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "et": "Estonian",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "uk": "Ukrainian",
    "be": "Belarusian",
    "ka": "Georgian",
    "hy": "Armenian",
    "az": "Azerbaijani",
    "kk": "Kazakh",
    "ky": "Kyrgyz",
    "uz": "Uzbek",
    "mn": "Mongolian",
    "vi": "Vietnamese",
    "th": "Thai",
    "id": "Indonesian",
    "ms": "Malay",
    "tl": "Filipino",
    "he": "Hebrew",
    "fa": "Persian",
    "ur": "Urdu",
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "ml": "Malayalam",
    "kn": "Kannada",
    "gu": "Gujarati",
    "pa": "Punjabi",
    "mr": "Marathi",
    "ne": "Nepali",
    "si": "Sinhala",
    "my": "Burmese",
    "km": "Khmer",
    "lo": "Lao",
    "jw": "Javanese",
    "su": "Sundanese",
    "af": "Afrikaans",
    "zu": "Zulu",
    "xh": "Xhosa",
    "st": "Sesotho",
    "tn": "Tswana",
    "ss": "Swati",
    "ve": "Venda",
    "ts": "Tsonga",
    "yo": "Yoruba",
    "ig": "Igbo",
    "ha": "Hausa",
    "sw": "Swahili",
    "am": "Amharic",
    "om": "Oromo",
    "so": "Somali",
    "ti": "Tigrinya",
    "eu": "Basque",
    "ca": "Catalan",
    "gl": "Galician",
    "is": "Icelandic",
    "ga": "Irish",
    "mt": "Maltese",
    "cy": "Welsh",
    "mk": "Macedonian",
    "sq": "Albanian",
    "sr": "Serbian",
    "bs": "Bosnian",
    "me": "Montenegrin"
};
let source, resultAction;
for (const [code,name] of Object.entries(languages).sort((a,b) => a[1].localeCompare(b[1]))) {
    el("src").add(new Option(name,code));
    if (code !== "auto") el("dst").add(new Option(name,code));
}
el("src").value = "auto";
el("dst").value = "en";
function updatePanel() {
    const translating = el("action").value === "translate";
    el("translator").hidden = !translating;
    el("instructions").hidden = translating;
    document.querySelector('label[for="instructions"]').hidden = translating;
    el("ask").textContent = translating ? "Translate" : "Ask Cherry";
    el("result").hidden = true;
    el("swap").disabled = el("src").value === "auto";
    el("notice").textContent = ({
        cherry:"Uses Cherry routing, which may include cloud models.",
        offline:"Uses installed language packs on this computer.",
        groq:"The text below will be sent to Groq.",
        gemini:"The text below will be sent to Gemini."
    })[el("engine").value];
    el("status").textContent = translating ? "" : "Uses the model selected in Cherry.";
}
for (const id of ["action","src","dst","engine"]) el(id).onchange = updatePanel;
el("original").oninput = updatePanel;
el("swap").onclick = () => {
    if (!el("result").hidden && !composing) el("original").value = el("output").value;
    [el("src").value,el("dst").value] = [el("dst").value,el("src").value];
    updatePanel();
};
el("copy").onclick = async () => {
    try {
        await navigator.clipboard.writeText(el("output").value);
        el("status").textContent = "Copied.";
    } catch {
        el("output").select();
        el("status").textContent = "Press Ctrl+C to copy.";
    }
};
async function readSource() {
    if (composing) {
        const draft = await messenger.compose.getComposeDetails(tabId);
        return {subject:draft.subject || "", isPlainText:draft.isPlainText, body:draft.plainTextBody ??
            await messenger.messengerUtilities.convertToPlainText(draft.body || "")};
    }
    if (!messageId) throw new Error("Open one message and click Cherry again.");
    const header = await messenger.messages.get(messageId);
    return {subject:header.subject || "", body:await messageBody(messageId)};
}

async function init() {
    const actions = standalone ? [["translate","Cherry Translate"]] : translatingSelection ? [["translate","Translate selected text"]] :
        composing ? [["polish","Polish draft"],["translate","Translate draft"]] :
        [["explain","Explain message"],["translate","Translate message"],["reply","Draft a reply"],["event","Prepare calendar event"]];
    for (const [value,label] of actions) el("action").add(new Option(label,value));
    if (standalone) source = {subject:"Cherry Translate",body:""};
    else if (translatingSelection) {
        const body = messenger.extension.getBackgroundPage().takeTranslationSelection(params.get("ticket"));
        if (!body) throw new Error("Select the text again and choose Translate with Cherry.");
        source = {subject:"",body};

    } else {
        source = await readSource();
    }
    el("subject").textContent = translatingSelection ? "Selected text" : source.subject || "(No subject)";
    el("original").value = source.body;
    el("original").readOnly = composing;
    updatePanel();
    if (standalone) el("original").focus();
    el("ask").disabled = false;
}

el("ask").onclick = async () => {
    const controls = ["ask","action","engine","src","dst","original","swap"].map(el);
    const previous = controls.map(control => control.disabled);
    controls.forEach(control => control.disabled = true);
    el("result").hidden = true;
    const action = el("action").value;
    el("status").textContent = "Waiting for Cherry…";
    try {
        if (composing) {
            source = await readSource();
            const changed = el("original").value !== source.body;
            el("original").value = source.body;
            if (changed && action === "translate") {
                throw new Error("The draft changed. Review the updated text and click Translate again.");
            }
        }
        let request = {subject:source.subject,body:source.body,action,instructions:el("instructions").value.trim()};
        if (action === "translate") {
            const src = el("src").value, dst = el("dst").value, body = el("original").value;
            if (!body.trim()) throw new Error("Enter some text to translate.");
            const origin = src === "auto" ? "Detect the source language." : "Source language is " + languages[src] + ".";
            request = {action,subject:"",body,src,dst,engine:el("engine").value,
                instructions:origin + " Translate into " + languages[dst] + ". Return only the translation."};
        }
        const response = await ask(request);
        resultAction = action;
        el("output").value = response.text;
        el("result").hidden = false;
        el("apply").hidden = action !== "reply" && !composing;
        el("apply").textContent = composing ? (source.isPlainText ? "Use in current draft" : "Select revised text to copy") : "Open reply draft";
        el("status").textContent = response.engine || "";
    } catch (error) { el("status").textContent = error.message; }
    finally { controls.forEach((control,i) => control.disabled = previous[i]); }
};
el("apply").onclick = async () => {
    if (composing) {
        if (source.isPlainText) {
            try {
                const current = await readSource();
                if (!current.isPlainText || current.body !== source.body) {
                    el("status").textContent = "The draft changed. Click Ask Cherry again or copy the text below.";
                    return;
                }
                await messenger.compose.setComposeDetails(tabId, {plainTextBody:el("output").value});
                el("status").textContent = "Updated the open draft. Press Ctrl+S in Thunderbird to save.";
                el("apply").disabled = true;
            } catch (error) { el("status").textContent = error.message; }
            return;
        }
        el("output").focus(); el("output").select();
        el("status").textContent = "Press Ctrl+C and paste the selected text into your draft.";
    } else if (resultAction === "reply") {
        el("apply").disabled = true;
        try {
            await messenger.compose.beginReply(messageId, "replyToSender", {
                isPlainText:true, plainTextBody:el("output").value});
            el("status").textContent = "Reply opened in Thunderbird. Use Ctrl+S to keep it in Drafts.";
        } catch (error) { el("apply").disabled = false; el("status").textContent = error.message; }
    }
};
el("ask").addEventListener("click", () => { el("apply").disabled = false; });
init().catch(error => { el("status").textContent = error.message; });
