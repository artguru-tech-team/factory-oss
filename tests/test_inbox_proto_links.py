"""An Inbox item that mentions a prototype links to that prototype's page in the factory, on its line and inside it.

template/ui/protolink.js runs in node with the few page helpers it calls. One test per acceptance case of the
validated prototype; tests/test_inbox_proto_links_browser.mjs clicks the real links in a browser.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "template" / "factory.html").read_text()
SRC = (ROOT / "template" / "ui" / "protolink.js").read_text()

SCRIPT = r"""
const vm=require("vm"),src=require("fs").readFileSync(0,"utf8");
const ver=(v,status,agent="proto-agent")=>({v,status,date:"2026-12-28T10:00:00Z",agent});
const protos=[
  {id:"shop-gift-cards",product:"shop",project:"shop-run",feature:"Gift cards at checkout",versions:[ver(2,"waiting"),ver(1,"superseded")]},
  {id:"notes-banner",product:"notes",project:"notes-sync",feature:"Offline banner",versions:[ver(1,"waiting")]},
  {id:"shop-loyalty",product:"shop",project:"shop-misc",feature:"Loyalty points",versions:[ver(1,"waiting")]},
  {id:"shop-wish",product:"shop",project:"shop-misc",feature:"Wish list",versions:[ver(1,"validated")]}];
const projects={"shop-run":{product:"shop"},"notes-sync":{product:"notes"},"shop-misc":{product:"shop"},"notes-import":{product:"notes"}};
const levers={
  named:{id:"a1",project:"shop-run",title:"Validate the gift cards prototype",context:"Prototype shop-gift-cards v2 is waiting for review."},
  old:{id:"a2",project:"shop-run",title:"Validate the gift cards prototype",context:"Prototype shop-gift-cards v1 is waiting for review."},
  project:{id:"a3",project:"notes-sync",title:"The offline banner prototype is ready",context:"Where does retry go?"},
  several:{id:"a4",project:"shop-misc",title:"Which prototype sets the layout?",context:"Both reuse the summary."},
  none:{id:"a5",project:"notes-import",title:"Is the import prototype still wanted?",context:"No answer for 4 days."},
  gone:{id:"a6",project:"notes-import",title:"Is the import wizard still wanted?",context:"Prototype notes-import-wizard v1 has had no answer."},
  goneCase:{id:"a7",project:"notes-import",title:"Manual case c2 checked?",context:"Check it.",case:"notes-old-thing v3 c2"},
  plain:{id:"a8",project:"shop-run",title:"Merge PR #212",context:"Review loop is clean."},
  two:{id:"a9",project:"shop-misc",title:"Loyalty or wish list first?",context:"shop-wish and shop-loyalty share a header."},
  loose:{id:"a11",project:"notes-import",title:"Ship the prototype two-step-checkout flow?",context:"See the prototype follow-up-to-review notes.",case:"c4"},
  prefix:{id:"a10",project:"shop-run",title:"Is shop-gift-cards-v3 a new prototype?",context:"Not registered."},
  upper:{id:"a12",project:"shop-run",title:"Prototype Shop-Gift-Cards v2 or the prototype Follow-Up-Notes v1?",context:""}};
const handlers={},opened=[],out={};
const ctx=vm.createContext({DATA:{protos,products:{shop:{name:"Demo shop"},notes:{name:"Notes app"}},levers:Object.values(levers)},
  proj:id=>projects[id],prodOK:p=>p==="all"||p in projects||["shop","notes"].includes(p),ago:()=>"2h",location:{hash:"",reloads:0,reload(){this.reloads++}},
  hrefOf:(p,...v)=>"#/"+p+"/"+v.join("/"),navOk:()=>true,openInboxItem:(id,prod)=>{opened.push([id,prod]);return true},route:{product:"shop"},
  document:{addEventListener:(t,f)=>{handlers[t]=f}},addEventListener:(t,f)=>{handlers["win:"+t]=f}});
vm.runInContext(src+";globalThis.t={plRefs,plChip,plBoxes,plRoute,plBack,st:()=>({plGo,plFrom,plFromProd,plProject,protoSearch,protoStatus}),set:(k,v)=>{if(k==='from')plFrom=v}}",ctx);
const {t}=ctx;
for(const [k,l] of Object.entries(levers))out[k]={chip:t.plChip(l),box:t.plBoxes(l),refs:t.plRefs(l).map(r=>({kind:r.kind,id:r.id,asked:r.asked,how:r.how}))};
// a link to one version: the drawer opens on it, from Flow's Prototypes drawer
ctx.location.hash="#/shop/projects/prototypes/shop-gift-cards/v1";out.route=t.plRoute();out.routeSt=t.st();
ctx.location.hash="#/shop/projects/prototypes?project=shop-misc";out.listRoute=t.plRoute();out.listSt=t.st();
ctx.location.hash="#/shop/projects/flow";out.noRoute=t.plRoute();
ctx.location.hash="#/shop/projects/prototypes/%E0%A4%A/v1";out.badRoute=t.plRoute();out.badSt=t.st();
// a click on a chip: remembers the item, lets the link navigate
const target=hit=>({closest:sel=>hit[sel]||null});
let prevented=false;const ev=hit=>({target:target(hit),preventDefault(){prevented=true}});
handlers.click(ev({"a[data-pl-from]":{dataset:{plFrom:"a2"}}}));out.clicked={st:t.st(),prevented};
out.back=t.plBack();
ctx.location.hash="#/shop/pipeline/flow/items/protos";handlers["win:hashchange"]();out.keptOnProtos=t.st().plFrom;
handlers.click(ev({"[data-pl-back]":{}}));out.afterBack={opened:[...opened],st:t.st()};
t.set("from","a2");ctx.location.hash="#/all/agents/sessions";handlers["win:hashchange"]();out.leftProtos=t.st().plFrom;
// protos.json could not be read
ctx.DATA.protoError="protos.json is not a list";
out.err={named:{chip:t.plChip(levers.named),box:t.plBoxes(levers.named)},project:t.plChip(levers.project),plain:t.plChip(levers.plain)+t.plBoxes(levers.plain)};
handlers.click(ev({"[data-pl-retry]":{}}));out.reloads=ctx.location.reloads;
process.stdout.write(JSON.stringify(out));
"""


def _helpers():
    """The page's own helpers the module calls: esc, T, the prototype labels and dots, the regex escape."""
    keep = [re.search(rf"^{pat}.*$", PAGE, re.M).group(0) for pat in (
        r"const esc=", r"const T=", r"const PROTO_LABEL=", r"const protoDot=", r"const protoLatest=", r"const pmTalkReEsc=")]
    return "\n".join(keep) + '\nlet plGo=null,plFrom=null,plFromProd="all",plProject="",protoStatus="waiting",protoSearch="old";\n'


@unittest.skipUnless(shutil.which("node"), "needs node")
class InboxProtoLinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.out = json.loads(subprocess.run(["node", "-e", SCRIPT], input=_helpers() + SRC, capture_output=True,
                                                text=True, check=True, timeout=30).stdout)
        except subprocess.CalledProcessError as e:
            raise AssertionError(e.stderr)

    def href(self, html):
        return re.findall(r'href="([^"]+)"', html)

    def test_c1_named_version_chip_links_to_that_version(self):
        chip = self.out["named"]["chip"]
        self.assertIn("Prototype <span class=\"v\">v2</span>", chip)
        self.assertEqual(self.href(chip), ["#/shop/projects/prototypes/shop-gift-cards/v2"])
        self.assertIn('data-pl-from="a1"', chip)

    def test_c2_opened_item_shows_the_prototype_box(self):
        box, chip = self.out["named"]["box"], self.out["named"]["chip"]
        for text in ("Gift cards at checkout", ">v2<", "Waiting for you", "Open prototype v2"):
            self.assertIn(text, box)
        self.assertEqual(re.search(r'href="([^"]+)"[^>]*>Open prototype v2', box).group(1), self.href(chip)[0])

    def test_c3_chip_click_opens_the_drawer_and_leaves_the_row_closed(self):
        # the chip is drawn after the row's button, not inside it: its click never reaches the row's opener
        self.assertRegex(PAGE, r"ago\(l\.at\)\}</span>`\}</button>\$\{plChip\(l\)\}")
        self.assertNotIn("data-lever", self.out["named"]["chip"])
        # the click keeps the link's navigation and remembers the item
        self.assertEqual((self.out["clicked"]["prevented"], self.out["clicked"]["st"]["plFrom"]), (False, "a2"))
        # the link lands on Flow's Prototypes drawer and opens that prototype on version N
        self.assertEqual(self.out["route"], {"redirect": "#/shop/projects/prototypes"})
        self.assertEqual(self.out["routeSt"]["plGo"], {"id": "shop-gift-cards", "v": 1})
        self.assertEqual(self.out["routeSt"]["protoStatus"], "all")
        self.assertIn("if(plGo){openProto=plGo.id;openProtoVer=plGo.v;plGo=null}", PAGE)
        self.assertIn("const pl=plRoute();if(pl)return pl;", PAGE)
        self.assertIsNone(self.out["noRoute"])

    def test_c4_old_version_is_marked_and_offers_the_other(self):
        chip, box = self.out["old"]["chip"], self.out["old"]["box"]
        self.assertIn('class="pchip old"', chip)
        self.assertIn("v1 · old", chip)
        self.assertEqual(self.href(chip), ["#/shop/projects/prototypes/shop-gift-cards/v1"])
        self.assertIn("This item asked about v1. v2 has replaced it.", box)
        self.assertRegex(box, r'href="#/shop/projects/prototypes/shop-gift-cards/v2"[^>]*>Open v2 instead')

    def test_c5_no_id_one_prototype_in_project(self):
        chip, box = self.out["project"]["chip"], self.out["project"]["box"]
        self.assertEqual(self.href(chip), ["#/notes/projects/prototypes/notes-banner/v1"])
        self.assertIn("Prototype · matched by project", box)

    def test_c6_no_id_zero_or_several_prototypes_links_the_filtered_list(self):
        self.assertEqual(self.href(self.out["several"]["chip"]), ["#/shop/projects/prototypes?project=shop-misc"])
        self.assertEqual(self.href(self.out["none"]["chip"]), ["#/notes/projects/prototypes?project=notes-import"])
        self.assertIn("has 0 prototypes", self.out["none"]["box"])
        # the list link keeps that project's prototypes only: an exact project match, not the free-text search
        self.assertEqual(self.out["listRoute"], {"redirect": "#/shop/projects/prototypes"})
        st = self.out["listSt"]
        self.assertEqual((st["plProject"], st["protoSearch"], st["protoStatus"]), ("shop-misc", "", "all"))
        self.assertIn("if(plProject&&p.project!==plProject)return false;", PAGE)
        self.assertEqual(self.out["routeSt"]["plProject"], "")  # a link to one version keeps every project

    def test_c7_deleted_prototype_has_no_link(self):
        for k, name in (("gone", "notes-import-wizard v1"), ("goneCase", "notes-old-thing v3")):
            chip, box = self.out[k]["chip"], self.out[k]["box"]
            self.assertIn(">Prototype deleted<", chip)
            self.assertEqual(self.href(chip), [])
            self.assertEqual(self.href(box), [])
            self.assertIn(name, box)
            self.assertIn("nothing to open", box)

    def test_c7_words_after_prototype_are_not_a_deleted_id(self):
        # a phrase or a case field in another shape is not read as a prototype id
        self.assertEqual([r["kind"] for r in self.out["loose"]["refs"]], ["list"])

    def test_malformed_link_still_routes(self):
        self.assertEqual(self.out["badRoute"], {"redirect": "#/shop/projects/prototypes"})
        self.assertEqual(self.out["badSt"]["plGo"], {"id": "%E0%A4%A", "v": 1})

    def test_case_and_none_of_reach_the_page(self):
        from factory import build
        item = {"id": "d1", "project": "p", "kind": "urgent", "title": "Manual case c2 checked?", "options": [["a", "Yes"]],
                "reco": "a", "case": "proto-x v2 c2", "none_of": ["proto-y"]}
        lv = build.lever(item)
        self.assertEqual((lv["case"], lv["none_of"]), ("proto-x v2 c2", ["proto-y"]))
        self.assertNotIn("case", build.lever({**item, "case": None, "none_of": None}))

    def test_c8_no_prototype_no_chip_no_box(self):
        self.assertEqual((self.out["plain"]["chip"], self.out["plain"]["box"]), ("", ""))
        self.assertEqual(self.out["err"]["plain"], "")
        # an id that only starts like a known one is not that prototype: the project's own one is matched instead
        self.assertEqual(self.out["prefix"]["refs"][0]["how"], "project")

    def test_c9_unreadable_protos_json(self):
        err = self.out["err"]
        for chip in (err["named"]["chip"], err["project"]):
            self.assertIn("Prototype link unavailable", chip)
            self.assertEqual(self.href(chip), [])
        self.assertIn("data-pl-retry", err["named"]["box"])
        self.assertIn("The answer below still saves", err["named"]["box"])
        self.assertEqual(self.out["reloads"], 1)
        # the box sits in the form above the options: Save answer stays in the form, untouched
        self.assertIn("${plBoxes(l)}${snzContext(l)}", PAGE)

    def test_c10_banner_back_to_the_item(self):
        back = self.out["back"]
        self.assertIn("Opened from Inbox item <span class=\"mono\">a2</span>", back)
        self.assertIn("Validate the gift cards prototype", back)
        self.assertIn("data-pl-back", back)
        self.assertEqual(self.out["keptOnProtos"], "a2")  # Flow's Prototypes drawer keeps it
        self.assertEqual(self.out["afterBack"]["opened"], [["a2", "shop"]])  # back to the Inbox the chip was clicked in
        self.assertIsNone(self.out["afterBack"]["st"]["plFrom"])
        self.assertIsNone(self.out["leftProtos"])
        self.assertIn('$("#protoDwSlide").innerHTML=plBack()+renderProtoDrawer(proto,v,prod);', PAGE)

    def test_two_named_prototypes_chip_and_boxes(self):
        two = self.out["two"]
        self.assertEqual([r["id"] for r in two["refs"]], ["shop-wish", "shop-loyalty"])
        self.assertIn("+1", two["chip"])
        self.assertEqual(two["box"].count('class="pbox'), 2)

    def test_fallback_reads_only_lowercase_ids(self):
        # a factory id is lowercase: mixed-case prose after "Prototype" is no deleted prototype
        self.assertEqual(self.out["upper"]["refs"], [{"kind": "ok", "id": "shop-gift-cards", "asked": 2, "how": "project"}])

    def test_focus_card_shows_the_prototype_box(self):
        focus = (ROOT / "template" / "ui" / "focus.js").read_text()
        self.assertIn('${plBoxes(l)}<div class="fc-ctx">', focus)


if __name__ == "__main__":
    unittest.main()
