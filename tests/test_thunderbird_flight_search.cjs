const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

test("flight search reads itinerary headers across pages before opening message bodies", async () => {
    const individual = (id, received, subject, body) => ({id, date:new Date(received), subject, body});
    const old = Array.from({length:24}, (_,i) => individual(i, "2019-07-01", "Hotel sale", ""));
    const title = "Ryanair Travel Itinerary";
    const leg = (day, route) => "Your flight information FR123 " + day + " Departure time - 10:00 Arrival time - 12:00 " + route;
    const mails = old.concat([
        individual(25, "2026-10-12", title, leg("13 Oct 26","(AAA) - (BBB)")),
        individual(26, "2026-10-13", title, leg("21 Dec 26","(AAA) - (BBB)")),
        individual(27, "2026-12-01", title, leg("10 Jan 27","(BBB) - (AAA)"))
    ]);
    const calls = [], opened = [];
    let remaining;
    const api = {
        async query(q) {
            calls.push(q);
            assert.ok(!q.fullText);
            const rows = mails.filter(h => !q.subject || h.subject.includes(q.subject));
            remaining = rows.slice(1);
            return {messages:rows.slice(0,1), id:remaining.length ? "next" : null};
        },
        async continueList() { return {messages:remaining}; }
    };
    const source = fs.readFileSync(path.join(__dirname,"../thunderbird/commands.js"),"utf8");
    const ctx = vm.createContext({document:{getElementById:()=>({})},messenger:{messages:api},
        messageBody:async id=>{opened.push(id);return mails.find(h=>h.id===id).body;}});
    vm.runInContext(source.slice(0,source.indexOf('field("form").onsubmit')),ctx);
    const r = await ctx.searchMailbox({term:"Ryanair"},false,"Find booking emails for outbound and return flights");
    assert.equal(calls[0].subject,title);
    assert.deepEqual(opened,[27,26,25]);
    assert.equal(ctx.hasUpcomingRoundTrip(r.messages,new Date("2026-12-04")),true);
    assert.equal(ctx.hasUpcomingRoundTrip([r.messages[0],r.messages[2]],new Date("2026-12-04")),false);
});
