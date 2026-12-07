const endpoint = "http://127.0.0.1:48273";
const encoder = new TextEncoder();
const key = crypto.subtle.importKey("raw", encoder.encode(CHERRY_PAIR_KEY),
    {name: "HMAC", hash: "SHA-256"}, false, ["sign"]);

async function signature(value) {
    const bytes = await crypto.subtle.sign("HMAC", await key, encoder.encode(value));
    return Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, "0")).join("");
}

async function post(path, proof, body) {
    return fetch(endpoint + path, {method: "POST", headers: {"X-Cherry-Proof": proof}, body,
        cache: "no-store", credentials: "omit", redirect: "error", signal: AbortSignal.timeout(4000)});
}

const mailboxCommands = new Map();
function takeMailboxCommand(ticket) {
    const command = mailboxCommands.get(ticket);
    mailboxCommands.delete(ticket);
    return command;
}

async function readMatchingMail({term, since, until}) {
    const dates = {};
    if (since) dates.fromDate = new Date(since + "T00:00:00");
    if (until) dates.toDate = new Date(until + "T23:59:59.999");
    async function headers(field) {
        const result = [];
        let page = await messenger.messages.query({...dates, [field]:term});
        while (page) {
            result.push(...page.messages);
            page = page.id ? await messenger.messages.continueList(page.id) : null;
        }
        return result;
    }
    const matches = new Map((await Promise.all([headers("author"), headers("subject")]))
        .flat().map(header => [header.headerMessageId || header.id, header]));
    const latest = [...matches.values()].sort((a,b) => b.date - a.date).slice(0,8);
    const messages = await Promise.all(latest.map(async header => {
        const entry = {subject:(header.subject || "").slice(0,500),
            sender:(header.author || "").slice(0,500), date:header.date};
        try {
            const parts = await messenger.messages.listInlineTextParts(header.id);
            const plain = parts.filter(part => part.contentType === "text/plain").map(part => part.content).join("\n");
            const text = plain.trim() ? plain : (await Promise.all(parts.filter(part => part.contentType === "text/html")
                .map(part => messenger.messengerUtilities.convertToPlainText(part.content)))).join("\n");
            entry.body = text.length > 2000 ? text.slice(0,1500) + "\n[excerpt omitted]\n" + text.slice(-500) : text;
        } catch {
            entry.error = "Thunderbird could not read this message body.";
        }
        return entry;
    }));
    return {total:matches.size, messages};
}

async function checkDraft(prefix = "") {
    try {
        const challenge = await fetch(endpoint + prefix + "/challenge", {cache: "no-store", redirect: "error",
            credentials: "omit", signal: AbortSignal.timeout(4000)});
        if (!challenge.ok) return;
        const id = await challenge.text();
        if (!/^[0-9a-f]{32}$/.test(id)) return;
        const nonce = crypto.randomUUID();
        const response = await post(prefix + "/claim/" + nonce, await signature("claim:" + id + ":" + nonce));
        if (!response.ok) return;
        const payload = await response.text();
        if (response.headers.get("X-Cherry-Proof") !== await signature(nonce + ":" + payload)) return;
        const data = JSON.parse(payload);
        if (prefix === "/read-mail") {
            let result;
            try { result = await readMatchingMail(data); }
            catch (error) { result = {error:"Thunderbird search failed: " + error.message}; }
            const body = JSON.stringify(result);
            await post(prefix + "/result", await signature("result:" + id + ":" + body), body);
            return;
        }
        let result = "saved";
        try {
            if (prefix === "/mailbox") {
                if (typeof data.command !== "string" || !data.command.trim()) throw new Error("Missing command");
                const ticket = crypto.randomUUID();
                mailboxCommands.set(ticket, data.command);
                setTimeout(() => mailboxCommands.delete(ticket), 60000);
                await messenger.tabs.create({url:messenger.runtime.getURL("commands.html") + "#ticket=" + ticket});
            } else {
                const {to, subject, body} = data;
                await messenger.messages.saveMessage({to: to || [], subject, plainTextBody: body,
                    isPlainText: true}, {mode: "draft"});
            }
        } catch {
            result = "failed";
        }
        await post(prefix + "/" + result, await signature(result + ":" + id));
    } catch {
        // Cherry only listens while a user is saving a draft.
    } finally {
        setTimeout(() => checkDraft(prefix), 4000);
    }
}
checkDraft();
checkDraft("/mailbox");
checkDraft("/read-mail");
