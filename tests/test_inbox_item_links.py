"""A link to an inbox item (an ask id) opens that item, wherever the owner is.

The page script runs in node with only what the opener touches stubbed: which tab holds the item, what is set to open
it, and whether the page was told to redraw when the address does not change. tests/test_inbox_item_links_browser.mjs
clicks the real links in a browser.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from factory import build

PAGE = (Path(__file__).resolve().parent.parent / "template" / "factory.html").read_text()

SCRIPT = r"""
const vm=require("vm"),src=require("fs").readFileSync(0,"utf8");
const events=[];
const ctx=vm.createContext({
  DATA:{levers:[{id:"a1"},{id:"a2",delegation:{status:"waiting",to:{type:"person",id:"sam"}}},{id:"a3",delegation:{status:"picked",to:{type:"worker",id:"w"}}},
    {id:"a4",delegation:{status:"done",to:{type:"worker",id:"w"}}},
    {id:"a5",project:"p",delegation:{status:"queued",to:{type:"worker",id:"w"}},returned:{who:{type:"worker",id:"w"}}},  // sent again after a return
    {id:"a6",project:"p",returned:{who:{type:"worker",id:"w"}}},  // came back and waits on the owner
    {id:"a10",project:"p",delegation:{status:"waiting",to:{type:"person",id:"me"}}},  // sent to the signed-in viewer: it waits on them
    {id:"a7"},{id:"a8",delegation:{status:"waiting",to:{type:"person",id:"sam"}}}]},  // answered in this session; answered while sent on
  answers:{a4:{choice:"a"},a7:{choice:"a"},a8:{choice:"a"}},proj:()=>({product:"p"}),
  navOk:()=>true,dlHolds:l=>l.id==="a10",snzAsleep:()=>false,SNZ:{},askDlg:{open:false},askClose(){},
  hrefOf:(p,...v)=>"#/"+p+"/"+v.join("/"),location:{hash:""},HashChangeEvent:class{constructor(t){this.type=t}},
  dispatchEvent:e=>events.push(e.type),
});
vm.runInContext(src+";globalThis.t={inboxTabOf,openInboxItem,state:()=>({pendingOpenLever,pendingOpenDl,jump:inboxJump&&inboxJump.id})}",ctx);
const {t}=ctx,out={tabs:["a1","a2","a3","a4","a5","a6","a7","a8","a9","a10"].map(t.inboxTabOf)};
const open=(id,hash)=>{events.length=0;ctx.location.hash=hash;t.openInboxItem(id);return {hash:ctx.location.hash,events:[...events],...t.state()}};
out.same=open("a1","#/all/inbox/waiting");      // already on the tab: no hashchange comes by itself
out.other=open("a1","#/all/agents/sessions");
out.person=open("a2","#/all/inbox/waiting");
out.worker=open("a3","#/all/inbox/waiting");
out.gone=open("a9","#/all/inbox/waiting");
process.stdout.write(JSON.stringify(out));
"""


def _extract():
    start = PAGE.index("const inboxTabOf=")
    end = PAGE.index("\n}\n", PAGE.index("function openInboxItem", start)) + 3
    keep = re.findall(r"^const (?:DL_ACTIVE|dlActive|dlListed|dlIn|dlDelegated|dlQueue)=.*$", PAGE, re.M)
    return "let pendingOpenLever=null,pendingOpenDl=null,inboxJump=null;\n" + "\n".join(keep) + "\n" + PAGE[start:end]


@unittest.skipUnless(shutil.which("node"), "needs node")
class InboxItemLinkTest(unittest.TestCase):
    def test_link_to_an_inbox_item_opens_it(self):
        # the decision log names the item of each row, so a closed item's id can be linked to its row
        box = {"resolved": [{"id": "a7", "project": "b", "title": "t", "options": [["a", "A"]], "reco": "a", "resolvedAt": "2026-12-01T10:00:00Z"}],
               "items": []}
        self.assertEqual(build.log_rows(box, [], {"b"})[0]["item"], "a7")

        try:
            out = json.loads(subprocess.run(["node", "-e", SCRIPT], input=_extract(), capture_output=True, text=True,
                                            check=True, timeout=30).stdout)
        except subprocess.CalledProcessError as e:
            self.fail(e.stderr)
        # each item opens on the tab that lists it, by the lists' own predicates: one sent on is not in Waiting on me
        # (a5 is back in a worker's queue after a return, a6 is back with the owner); an answered one is in Decisions
        # (a4: a worker finished it, a7 and a8 were answered in this session); a10 was sent to the viewer, so it waits on them
        self.assertEqual(out["tabs"], ["waiting", "delegated", "queue", "history", "queue", "waiting", "history", "history", "history", "waiting"])
        # a link to the tab you are on changes no address: the page is told to redraw, and opens the row
        self.assertEqual(out["same"], {"hash": "#/all/inbox/waiting", "events": ["hashchange"], "pendingOpenLever": "a1", "pendingOpenDl": None, "jump": "a1"})
        # from another screen the address changes and the browser sends the hashchange itself
        self.assertEqual((out["other"]["hash"], out["other"]["events"]), ("#/all/inbox/waiting", []))
        self.assertEqual((out["person"]["hash"], out["person"]["pendingOpenDl"], out["person"]["pendingOpenLever"]), ("#/all/inbox/delegated", "a2", None))
        self.assertEqual((out["worker"]["hash"], out["worker"]["pendingOpenDl"]), ("#/all/inbox/queue", "a3"))
        self.assertEqual((out["gone"]["hash"], out["gone"]["pendingOpenLever"], out["gone"]["pendingOpenDl"]), ("#/all/inbox/history", None, None))


if __name__ == "__main__":
    unittest.main()
