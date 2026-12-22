import * as fs from "fs";
import { synthTemplate } from "../support/templateSynth";
test("probe", () => {
    const s: any = synthTemplate("commercial" as any);
    const out: string[] = [];
    for (const [n, t] of Object.entries<any>(s.templates)) {
        const keys = Object.keys(t.Outputs ?? {});
        if (/Storage/.test(n)) out.push(`${n} ${keys.length}`);
        for (const k of keys) if (/UploadSession/i.test(k)) out.push("   " + k);
    }
    fs.writeFileSync("/tmp/probe-after.txt", out.join("\n"));
});
