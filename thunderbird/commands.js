const field = id => document.getElementById(id);
let selected = [];
let revision = 0;
let loading = false;
let busy = false;
let lastExchange = null;

function ready() {
    field("run").disabled = loading || busy;
    field("include").disabled = loading || busy || selected.length === 0;
}
async function loadSelection() {
    const current = ++revision;
    const params = new URLSearchParams(location.hash.slice(1));
    const id = Number(params.get("source"));
    selected = [];
    lastExchange = null;
    loading = true;
    ready();
    let headers = [];
    let info = "";
    try {
        const tab = id ? await messenger.tabs.get(id) : {};
        if (tab.type === "mail" || tab.mailTab) {
            let page = await messenger.mailTabs.getSelectedMessages(id);
            while (page) {
                headers.push(...page.messages);
                if (headers.length > 50 || (headers.length === 50 && page.id)) {
                    if (page.id) await messenger.messages.abortList(page.id);
                    throw new Error("Select up to 50 emails, then click Cherry commands again.");
                }
                page = page.id ? await messenger.messages.continueList(page.id) : null;
            }
        } else if (tab.type === "messageDisplay") {
            const message = await messenger.messageDisplay.getDisplayedMessage(id);
            if (message) headers = [message];
        }
    } catch (error) {
        headers = [];
        info = error.message;
    }
    if (revision !== current) return;
    selected = headers;
    field("include").checked = selected.length > 0;
    field("count").textContent = selected.length ? "Include " + selected.length + " selected message(s)" : "No messages selected";
    field("subjects").replaceChildren(...selected.map(h => {
        const li = document.createElement("li"); li.textContent = h.subject || "(No subject)"; return li;
    }));
    field("status").textContent = info || (selected.length ? "" : "Ask Cherry to find messages by sender or topic, summarize your inbox, or prepare calendar items.");
    loading = false;
    ready();
    if (params.has("ticket")) {
        const command = messenger.extension.getBackgroundPage().takeMailboxCommand(params.get("ticket"));
        if (command) {
            field("command").value = command;
            field("form").requestSubmit();
        }
    }
}

// Only skip planning when the search scope is explicit and has no extra filters.
function directSearch(text) {
    if (/\b(unread|read only|since|before|after|between|today|yesterday|last|this week|subject|older|newer|except|excluding)\b|\d/i.test(text)) return null;
    const sender = text.match(/\b(?:emails?|messages?|mail)\s+from\s+([\w.@+-]+)(?=\s*(?:$|[.,;]|\band\s+(?:make|prepare|create|summarize|tell|list)\b))/i);
    const keyword = text.match(/\b(?:find|search for|look for|read|summarize)\s+(?:(?:my|the|all)\s+)*([a-z][\w-]+)\s+(?:(?:booking|confirmation|flight)\s+)*(?:emails?|messages?)\b/i);
    const term = sender?.[1] || (keyword && /^[A-Z]/.test(keyword[1]) ? keyword[1] : null);
    if (!term) return null;
    return {term, scope:/\binbox\b/i.test(text) ? "inbox" : "all", ...(sender ? {senderOnly:true} : {})};
}

async function readInBatches(headers, read) {
    const messages = [];
    for (let i = 0; i < headers.length; i += 4) {
        messages.push(...await Promise.all(headers.slice(i, i + 4).map(read)));
    }
    return messages;
}

async function searchMailbox(search, thorough, instructions) {
    const query = {};
    if (search.term) query[search.senderOnly ? "author" : "fullText"] = search.term;
    if (typeof search.unread === "boolean") query.unread = search.unread;
    if (search.fromDate) query.fromDate = new Date(search.fromDate + "T00:00:00");
    if (search.toDate) query.toDate = new Date(search.toDate + "T23:59:59.999");
    if (search.scope === "inbox") {
        const folders = await messenger.folders.query({specialUse:["inbox"]});
        query.folderId = folders.map(f => f.id);
        if (!query.folderId.length) return {total:0,messages:[]};
    }
    const booking = /\b(flights?|booking|itinerary|boarding)\b/i.test(instructions);
    const bookingSubject = /itinerar|itinéraire|booking confirmation|reservation confirmation|travel itinerary|buchungsbestätigung|reiseplan|conferma prenotazione|confirmation de réservation|flight details/i;
    const priority = h => booking && bookingSubject.test(h.subject) ? 1 : 0;
    async function candidates(filters, scanAll = false) {
        let latest = [], total = 0;
        const limit = thorough || booking ? 12 : 4;
        let page = await messenger.messages.query({...filters, messagesPerPage:thorough ? 100 : 16, autoPaginationTimeout:250});
        while (page) {
            total += page.messages.length;
            latest = latest.concat(page.messages).sort((a,b) => priority(b) - priority(a) || b.date - a.date).slice(0,limit);
            if (!thorough && !scanAll && total >= 16 && page.id) {
                await messenger.messages.abortList(page.id);
                return {latest,total,partial:true};
            }
            page = page.id ? await messenger.messages.continueList(page.id) : null;
        }
        return {latest,total,partial:false};
    }
    let matches;
    let senderPass = false;
    if (booking && search.term) {
        // Header searches avoid downloading years of marketing mail. Exhaust the
        // header pages: Thunderbird does not promise newest-first query results.
        const {fullText, ...filters} = query;
        if (/ryanair/i.test(search.term)) {
            matches = await candidates({...filters, subject:"Ryanair Travel Itinerary"}, true);
        }
        // Localized subjects, alternate formats and additional confirmations.
        const recentCutoff = Date.now() - 180 * 86400000;
        const recentItineraries = (matches?.latest || []).filter(h => h.date >= recentCutoff);
        const bySender = !thorough && recentItineraries.length >= 2 ? null :
            await candidates({...filters, author:query.author || search.term}, true);
        const evidence = [...(matches?.latest || []), ...(bySender?.latest || [])].filter(priority);
        if (evidence.length) {
            const unique = [...new Map(evidence.map(h => [h.id,h])).values()];
            unique.sort((a,b) => b.date - a.date);
            matches = {latest:unique.slice(0,12), total:unique.length, partial:unique.length >= 12};
            senderPass = true;
        } else if (query.author) {
            matches = bySender;
            senderPass = true;
        }
    }
    if (!senderPass) matches = await candidates(query, booking);
    const {latest,total,partial} = matches;
    field("status").textContent = "Reading " + latest.length + " matching messages…";
    const readBooking = async h => {
        let body = await messageBody(h.id, booking);
        // Keep the actual itinerary even when it follows long HTML/CSS or branding.
        if (booking) {
            const itinerary = body.search(/your flight information|departure time\s*[-:]/i);
            if (itinerary >= 0) body = body.slice(Math.max(0,itinerary - 320));
        }
        if (body.length > 7000) body = body.slice(0,5000) + "\n[excerpt omitted]\n" + body.slice(-2000);
        return {subject:h.subject,sender:h.author,date:h.date,body};
    };
    const returnTrip = !thorough && !search.fromDate && !search.toDate && senderPass &&
        /outbound/i.test(instructions) && /return/i.test(instructions) && !/\bpast|previous trip|last year/i.test(instructions);
    const messages = [];
    for (let i = 0; i < latest.length; i += 4) {
        messages.push(...await readInBatches(latest.slice(i,i+4), readBooking));
        if (returnTrip && hasUpcomingRoundTrip(messages, new Date())) break;
    }
    return {total,messages,partial,senderPass};
}

function hasUpcomingRoundTrip(messages, now) {
    const legs = [];
    for (const mail of messages) {
        const text = mail.body.replace(/\s+/g," ");
        const pattern = /\bFR\s*\d{1,5}\b.{0,180}?\b(\d{1,2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{4}|\d{2})\b.{0,60}?Departure time.{0,75}?Arrival time.{0,75}?\(([A-Z]{3})\)\s*[-–]\s*\(([A-Z]{3})\)/gi;
        for (const m of text.matchAll(pattern)) {
            const month = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ").indexOf(m[2].toLowerCase());
            const day = new Date(Number(m[3]) + (m[3].length === 2 ? 2000 : 0), month, Number(m[1]));
            if (day >= new Date(now.getFullYear(),now.getMonth(),now.getDate())) {
                legs.push({day,from:m[4],to:m[5]});
            }
        }
    }
    return legs.some(a => legs.some(b => a.from === b.to && a.to === b.from && a.day < b.day));
}
function review(item) {
    const box = document.createElement("fieldset");
    const legend = document.createElement("legend");
    legend.textContent = item.kind === "task" ? "Review task" : "Review event";
    box.append(legend);
    const task = item.kind === "task";
    const labels = {title:"Title",calendar:"Calendar",date:task?"Due date":"Date",start:task?"Due time":"Start time"};
    if (!task) Object.assign(labels,{end:"End time",end_date:"End date",location:"Location"});
    const inputs = {};
    for (const [key,label] of Object.entries(labels)) {
        const row = document.createElement("label");
        row.textContent = label;
        const input = document.createElement(key === "calendar" ? "select" : "input");
        if (key === "calendar") {
            input.add(new Option("Choose in Thunderbird", ""));
            calendarList().then(names => {
                for (const name of names) {
                    input.add(new Option(name,name));
                    if (name.toLowerCase() === (item.calendar || "").toLowerCase()) input.value = name;
                }
            }).catch(() => { input.title = "Calendar list unavailable. Choose a calendar during import."; });
        } else {
            input.type = ["date","end_date"].includes(key) ? "date" : ["start","end"].includes(key) ? "time" : "text";
            input.value = item[key] || "";
        }
        row.append(input); box.append(row); inputs[key] = input;
    }
    const button = document.createElement("button");
    button.textContent = task ? "Import task in Thunderbird" : "Import event in Thunderbird";
    const message = document.createElement("p");
    message.setAttribute("role","status");
    const uid = crypto.randomUUID();
    button.onclick = async () => {
        button.disabled = true;
        try {
            const proposal = {...item,uid};
            for (const [key,input] of Object.entries(inputs)) proposal[key] = input.value;
            const result = await ask({action:"import",instructions:"",subject:"",body:JSON.stringify(proposal)});
            message.textContent = result.text;
            button.textContent = "Reopen import";
        } catch (error) { message.textContent = error.message; }
        finally { button.disabled = false; }
    };
    box.append(button,message);
    return box;
}
let pendingCalendars;
function calendarList() {
    if (!pendingCalendars) {
        pendingCalendars = ask({action:"calendars",subject:"",instructions:"",body:location.hostname})
            .then(result => result.names).finally(() => { pendingCalendars = null; });
    }
    return pendingCalendars;
}

field("form").onsubmit = async ev => {
    ev.preventDefault();
    const instructions = field("command").value.trim();
    if (!instructions || loading || busy) return;
    const current = revision;
    const headers = field("include").checked ? selected.slice() : [];
    busy = true;
    ready();
    field("status").textContent = "Preparing your request…";
    try {
        let bytes = 0;
        const messages = await readInBatches(headers, async h => {
            const mail = {subject:h.subject, sender:h.author, date:h.date, body:await messageBody(h.id)};
            bytes += encoder.encode(JSON.stringify(mail)).length;
            if (bytes > 256 * 1024) throw new Error("These messages exceed the request limit. Select fewer emails.");
            return mail;
        });
        if (revision !== current) return;
        field("status").textContent = "Waiting for Cherry…";
        const quick = headers.length || lastExchange ? null : directSearch(instructions);
        let result = quick ? {search:quick} : await ask({action:"command",subject:"",
            body:JSON.stringify({messages, previousExchange:lastExchange}),instructions});
        let searched = "";
        if (result.search) {
            field("status").textContent = "Searching Thunderbird for " + (result.search.term || "matching messages") + "…";
            const thorough = field("thorough").checked || /\b(latest|newest|most recent|every|all matching|all emails)\b/i.test(instructions);
            const started = performance.now();
            const found = await searchMailbox(result.search, thorough, instructions);
            const searchSeconds = ((performance.now() - started)/1000).toFixed(1);
            searched = (thorough ? "Full search" : "Quick search") + (found.senderPass ? " in message headers" : "") +
                ": found " + (found.partial ? "at least " : "") + found.total + " matches. Read " + found.messages.length +
                " in " + searchSeconds + " s.";
            if (found.messages.length) {
                field("status").textContent = "Cherry is analyzing the matching messages…";
                searched += "\n" + found.messages.map(m => m.subject || "(No subject)").join("\n");
                const modelStarted = performance.now();
                result = await ask({action:"command",subject:"",instructions,body:JSON.stringify({
                    mailboxSearch:{...result.search,matchesExamined:found.total,partial:!!found.partial,
                        senderPass:!!found.senderPass},messages:found.messages,previousExchange:lastExchange})});
                searched += "\nModel response: " + ((performance.now()-modelStarted)/1000).toFixed(1) + " s.";
            } else {
                result = {text:"No matching messages found. Try a different sender, keyword, or date range.",items:[]};
            }
        }
        if (revision === current) lastExchange = {command:instructions, answer:result.text, items:result.items};
        const card = document.createElement("article");
        const heading = document.createElement("strong");
        heading.textContent = instructions;
        const answer = document.createElement("p");
        answer.className = "output"; answer.textContent = result.text;
        card.append(heading,answer,...(result.items || []).map(review));
        if (searched) {
            const sources = document.createElement("details");
            const label = document.createElement("summary");
            label.textContent = "Mailbox search results";
            const list = document.createElement("p");
            list.className = "output"; list.textContent = searched;
            sources.append(label,list); card.append(sources);
        }
        field("results").prepend(card);
        if (revision === current) field("status").textContent = "";
    } catch (error) { if (revision === current) field("status").textContent = error.message; }
    finally { busy = false; ready(); }
};
window.addEventListener("hashchange",loadSelection);
field("translator").onclick = async () => {
    try {
        await messenger.windows.create({url:messenger.runtime.getURL("panel.html") + "?mode=translator",
            type:"popup", width:620, height:710});
    } catch (error) { field("status").textContent = error.message; }
};
field("include").onchange = () => { lastExchange = null; };
loadSelection();
