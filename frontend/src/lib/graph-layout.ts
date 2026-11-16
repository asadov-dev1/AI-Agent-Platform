/**
 * Deterministic force-directed layout (Fruchterman-Reingold) for the
 * knowledge graph. Pure and dependency-free: the same nodes and edges
 * always produce the same positions, so the view is stable across
 * renders and testable.
 */
export interface LayoutNode { id: number }
export interface LayoutEdge { source: number; target: number }
export interface Point { x: number; y: number }

export function layoutGraph(
  nodes: LayoutNode[],
  edges: LayoutEdge[],
  width = 800,
  height = 520,
  iterations = 220,
): Map<number, Point> {
  const positions = new Map<number, Point>();
  const count = nodes.length;
  if (count === 0) return positions;
  const cx = width / 2;
  const cy = height / 2;
  if (count === 1) {
    positions.set(nodes[0].id, { x: cx, y: cy });
    return positions;
  }
  const ordered = [...nodes].sort((a, b) => a.id - b.id);
  // Start on a circle: deterministic and free of overlaps.
  const radius = Math.min(width, height) / 2 - 40;
  ordered.forEach((node, index) => {
    const angle = (2 * Math.PI * index) / count;
    positions.set(node.id, { x: cx + radius * Math.cos(angle), y: cy + radius * Math.sin(angle) });
  });
  const known = new Set(ordered.map((n) => n.id));
  const links = edges.filter((e) => known.has(e.source) && known.has(e.target) && e.source !== e.target);
  const k = Math.sqrt((width * height) / count) * 0.7;
  let temperature = width / 8;
  const cooling = temperature / (iterations + 1);

  for (let step = 0; step < iterations; step += 1) {
    const disp = new Map<number, Point>(ordered.map((n) => [n.id, { x: 0, y: 0 }]));
    for (let i = 0; i < count; i += 1) {
      for (let j = i + 1; j < count; j += 1) {
        const a = positions.get(ordered[i].id)!;
        const b = positions.get(ordered[j].id)!;
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let dist = Math.hypot(dx, dy);
        if (dist < 0.01) { dx = 0.01 * (i + 1); dy = 0.01 * (j + 1); dist = Math.hypot(dx, dy); }
        const force = (k * k) / dist;
        const da = disp.get(ordered[i].id)!;
        const db = disp.get(ordered[j].id)!;
        da.x += (dx / dist) * force; da.y += (dy / dist) * force;
        db.x -= (dx / dist) * force; db.y -= (dy / dist) * force;
      }
    }
    for (const link of links) {
      const a = positions.get(link.source)!;
      const b = positions.get(link.target)!;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const dist = Math.max(Math.hypot(dx, dy), 0.01);
      const force = (dist * dist) / k;
      const da = disp.get(link.source)!;
      const db = disp.get(link.target)!;
      da.x -= (dx / dist) * force; da.y -= (dy / dist) * force;
      db.x += (dx / dist) * force; db.y += (dy / dist) * force;
    }
    for (const node of ordered) {
      const p = positions.get(node.id)!;
      const d = disp.get(node.id)!;
      // Gentle pull toward the centre keeps disconnected components in view.
      d.x += (cx - p.x) * 0.02;
      d.y += (cy - p.y) * 0.02;
      const length = Math.max(Math.hypot(d.x, d.y), 0.01);
      const limited = Math.min(length, temperature);
      p.x = Math.min(width - 30, Math.max(30, p.x + (d.x / length) * limited));
      p.y = Math.min(height - 30, Math.max(30, p.y + (d.y / length) * limited));
    }
    temperature -= cooling;
  }
  return positions;
}
