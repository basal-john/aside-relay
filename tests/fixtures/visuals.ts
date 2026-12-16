/**
 * Real-shaped ```visual blocks for regression tests.
 * NEEDS_YOU is the visual from the chat "Many of the needs you are..." (Dec 2026) that rendered
 * as an empty card in the native iPhone app. SVG_SCRIPT adds inline SVG and a script that builds it.
 */
export const VISUAL_NEEDS_YOU = `<!doctype html><html><head><title>How a Needs you item is checked now</title><style>
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:stretch}
.box{flex:1 1 130px;background:var(--surface-primary);border-radius:var(--radius);padding:10px 12px}
.t{font-weight:600;font-size:13px}.s{font-size:11px;color:var(--muted-foreground);margin-top:2px}
.new{outline:1.5px solid var(--chart-1)}
.arrow{align-self:center;color:var(--muted-foreground);font-size:14px}
.rules{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin-top:12px}
.rule{border-left:2px solid var(--chart-1);padding:2px 10px}
.lbl{font-size:11px;color:var(--muted-foreground);margin:14px 0 6px}
</style></head><body>
<div class="row">
<div class="box"><div class="t">Feeders</div><div class="s">Slack log, Hex meetings, Reminders, chats</div></div>
<div class="arrow">→</div>
<div class="box new"><div class="t">Freshness check (new)</div><div class="s">Rule-based, no model tokens</div></div>
<div class="arrow">→</div>
<div class="box"><div class="t">AI vetting</div><div class="s">Same single Gemini call</div></div>
<div class="arrow">→</div>
<div class="box"><div class="t">Needs you</div><div class="s">Only what is still open</div></div>
</div>
<div class="lbl">An item drops out of the new check when</div>
<div class="rules">
<div class="rule"><div class="t">They answered</div><div class="s">Newer Slack reply or Jira comment, or ticket closed</div></div>
<div class="rule"><div class="t">Date passed</div><div class="s">"Re-check Mon" becomes a real date</div></div>
<div class="rule"><div class="t">Meeting is old</div><div class="s">Undated item from a past day, not repeated today</div></div>
<div class="rule"><div class="t">Chat is done</div><div class="s">Only chats waiting on you count</div></div>
</div></body></html>
`;

export const VISUAL_SVG_SCRIPT = `<!doctype html>
<html><head><title>Needs you pipeline</title><style>
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:stretch}
.box{flex:1 1 130px;background:var(--surface-primary);border-radius:var(--radius);padding:10px 12px}
.t{font-weight:600;font-size:13px}.s{font-size:11px;color:var(--muted-foreground);margin-top:2px}
.new{outline:1.5px solid var(--chart-1)}
.rules{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin-top:12px}
.rule{border-left:2px solid var(--chart-1);padding:2px 10px}
svg text{fill:var(--foreground);font-size:11px}
.bar{fill:var(--chart-1)}
.bar.done{fill:var(--chart-2)}
</style></head><body>
<div class="row">
<div class="box"><div class="t">Feeders</div><div class="s">Slack log, Hex meetings, Reminders, chats</div></div>
<div class="box new"><div class="t">Freshness check (new)</div><div class="s">Rule-based, no model tokens</div></div>
<div class="box"><div class="t">Needs you</div><div class="s">Only what is still open</div></div>
</div>
<svg id="chart" viewBox="0 0 320 120" width="100%" role="img" aria-label="Open items per feeder">
<g id="bars"></g>
</svg>
<div class="rules">
<div class="rule"><div class="t">They answered</div><div class="s">Newer Slack reply or Jira comment, or ticket closed</div></div>
<div class="rule"><div class="t">Date passed</div><div class="s">"Re-check Mon" becomes a real date</div></div>
</div>
<p id="status" class="s">Waiting for script</p>
<script>
const data = [['Slack', 7], ['Jira', 4], ['Meetings', 3], ['Chats', 2]];
const ns = 'http://www.w3.org/2000/svg';
const bars = document.getElementById('bars');
data.forEach(([label, value], index) => {
  const bar = document.createElementNS(ns, 'rect');
  bar.setAttribute('class', index === 0 ? 'bar' : 'bar done');
  bar.setAttribute('x', String(10 + index * 78)); bar.setAttribute('y', String(100 - value * 12));
  bar.setAttribute('width', '60'); bar.setAttribute('height', String(value * 12));
  const text = document.createElementNS(ns, 'text');
  text.setAttribute('x', String(14 + index * 78)); text.setAttribute('y', '114'); text.textContent = label + ' ' + value;
  bars.append(bar, text);
});
document.getElementById('status').textContent = 'Script ran: ' + data.length + ' feeders';
</script>
</body></html>
`;
