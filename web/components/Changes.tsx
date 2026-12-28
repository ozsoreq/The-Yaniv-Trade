import type { Change } from "@/lib/types";

export const Changes = ({ list, was = "Now", now = "New" }: { list: Change[]; was?: string; now?: string }) => (
  <div className="scroll"><table><thead><tr><th>Capability</th><th>Stock</th><th>Setting</th><th>{was}</th><th>{now}</th></tr></thead>
    <tbody>{list.map((c, i) => <tr key={i}><td>{c.capability}</td><td>{c.stock ?? "All"}</td><td>{c.setting}</td><td className="muted">{c.from}</td><td className="strong">{c.to}</td></tr>)}</tbody></table></div>
);
