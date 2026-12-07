const translationSelections = new Map();
function takeTranslationSelection(ticket) {
    const text = translationSelections.get(ticket);
    translationSelections.delete(ticket);
    return text;
}

messenger.menus.create({
    id: "cherry-translate-selection",
    title: "Translate with Cherry",
    contexts: ["selection"]
});
messenger.menus.onClicked.addListener(async info => {
    if (info.menuItemId !== "cherry-translate-selection" || !info.selectionText?.trim()) return;
    const ticket = crypto.randomUUID();
    translationSelections.set(ticket, info.selectionText);
    setTimeout(() => translationSelections.delete(ticket), 60000);
    try {
        await messenger.windows.create({
            url: messenger.runtime.getURL("panel.html") + "?mode=selection&ticket=" + ticket,
            type: "popup", width: 580, height: 610
        });
    } catch (error) {
        translationSelections.delete(ticket);
        throw error;
    }
});

async function openPanel(tab, mode) {
    const params = new URLSearchParams({tab: tab.id, mode});
    if (mode === "read") {
        const message = await messenger.messageDisplay.getDisplayedMessage(tab.id);
        if (message) params.set("message", message.id);
    }
    await messenger.windows.create({url: messenger.runtime.getURL("panel.html") + "?" + params,
        type: "popup", width: 580, height: 610});
}
messenger.messageDisplayAction.onClicked.addListener(tab => openPanel(tab, "read"));
messenger.composeAction.onClicked.addListener(tab => openPanel(tab, "compose"));

const commandTabs = new Map();
messenger.browserAction.onClicked.addListener(async source => {
    const base = messenger.runtime.getURL("commands.html");
    const previous = commandTabs.get(source.windowId);
    if (source.id === previous) return;
    const url = base + "#" + new URLSearchParams({source:source.id, refresh:Date.now()});
    if (previous != null) {
        try {
            const tab = await messenger.tabs.get(previous);
            if (tab.windowId === source.windowId && (!tab.url || tab.url.split("#")[0] === base)) {
                await messenger.tabs.update(previous, {url, active:true});
                return;
            }
        } catch { /* The tab was closed. */ }
    }
    const created = await messenger.tabs.create({windowId:source.windowId, url, active:true});
    commandTabs.set(source.windowId, created.id);
});
messenger.tabs.onRemoved.addListener(id => {
    for (const [windowId, tab] of commandTabs) if (tab === id) commandTabs.delete(windowId);
});
