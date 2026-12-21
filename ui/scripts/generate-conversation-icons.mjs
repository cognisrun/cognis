// Generates the conversation topic icon allowlist and its lazy UI icon chunk.
//
//   node scripts/generate-conversation-icons.mjs
//
// The curated list below was picked once from the installed lucide-svelte
// release: names that can stand for a conversation topic. Arrows, UI chrome
// (panels, layout, text formatting, chevrons, toggles, status variants such as
// *-off/*-plus/*-check) and brand marks are deliberately left out. Edit the list
// here, rerun the script, and commit both outputs:
//
// - cognis/core/conversation_icon_names.json: the allowlist the server uses to
//   validate generated and manual icons and to prompt the title model;
// - ui/src/lib/conversation-icons/conversation-icons.json: the icon nodes the
//   UI loads lazily to render them.
//
// The script fails when a curated name is missing from the installed package.
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const CURATED = `
activity alarm-clock album ambulance anchor apple archive armchair atom award axe baby backpack
badge-dollar-sign baggage-claim balloon banana bandage banknote barcode bath battery beaker bed beer
bell bike binoculars bird birdhouse bolt bone book bookmark book-open bot box boxes brain
briefcase briefcase-medical brush bug building building-2 bus cake calculator calendar calendar-days
camera car caravan carrot castle cat chart-bar chart-candlestick chart-line chart-pie chef-hat
chess-knight church clapperboard clipboard-list clock cloud cloud-sun clover code coffee cog coins
compass computer construction contact cookie cooking-pot cpu credit-card crown database diamond
dices dna dog dollar-sign door-open drafting-compass drama drill drone droplet drum dumbbell earth
egg euro ev-charger eye factory feather ferris-wheel file-spreadsheet file-text film fingerprint-pattern
fish flag flame flashlight flask-conical flower folder footprints fuel gamepad-2 gauge gavel
gem ghost gift glasses globe goal graduation-cap grape guitar hammer hand-coins hand-heart handshake
hard-drive hard-hat headphones heart heart-pulse helicopter hospital hotel hourglass house id-card
image inbox kayak key keyboard key-round lamp landmark languages laptop layers leaf library
lightbulb link lock luggage magnet mail map map-pin medal megaphone message-circle messages-square
mic microchip microscope milk monitor moon mountain music newspaper notebook package paint-bucket
palette paperclip party-popper paw-print pencil pen-tool phone phone-call piano piggy-bank pill
pizza plane plug plug-zap podcast presentation printer puzzle rabbit radio rainbow receipt recycle
refrigerator rocket roller-coaster rose route router rss ruler sailboat salad sandwich satellite
scale school scissors scroll server shell shield shield-alert shield-check ship shirt shopping-bag
shopping-cart shovel siren skull smartphone smile snail snowflake sofa solar-panel soup sparkles
speech sprout squirrel stamp star stethoscope sticky-note store sun sunrise sunset swatch-book
syringe tablets tag target telescope tent tent-tree terminal test-tube theater thermometer thumbs-up
ticket tickets-plane timer toilet toolbox tornado toy-brick tractor traffic-cone tram-front tree-palm
tree-pine trending-up trophy truck turtle tv umbrella university user users utensils van vault
vegan venetian-mask video volleyball vote wallet wand-sparkles warehouse washing-machine watch waves
weight wheat wifi wind wine workflow wrench zap
`;

const uiRoot = fileURLToPath(new URL('..', import.meta.url));
const iconsDir = `${uiRoot}/node_modules/lucide-svelte/dist/icons`;
const allowlistPath = `${uiRoot}/../cognis/core/conversation_icon_names.json`;
const chunkPath = `${uiRoot}/src/lib/conversation-icons/conversation-icons.json`;

const names = [...new Set(CURATED.split(/\s+/).filter(Boolean))].sort();
const lucideVersion = JSON.parse(await readFile(`${uiRoot}/node_modules/lucide-svelte/package.json`, 'utf8')).version;

const nodes = {};
for (const name of names) {
  let source;
  try {
    source = await readFile(`${iconsDir}/${name}.svelte`, 'utf8');
  } catch {
    throw new Error(`lucide-svelte ${lucideVersion} has no icon named "${name}".`);
  }
  const match = source.match(/const iconNode = (\[.*\]);/);
  if (!match) throw new Error(`Cannot read the icon node of "${name}".`);
  nodes[name] = JSON.parse(match[1]);
}

await writeFile(allowlistPath, `${JSON.stringify({ lucide_svelte: lucideVersion, names }, null, 2)}\n`);
await writeFile(chunkPath, `${JSON.stringify(nodes)}\n`);
console.log(`Wrote ${names.length} conversation icons from lucide-svelte ${lucideVersion}.`);
