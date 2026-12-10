// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export const licenseInventory = ".vite/frontend-licenses.json";

// Vite inventories the packages contributing JavaScript to the finished chunks.
// CSS imports and font assets in global.css are outside that inventory.
const stylePackages = ["@fontsource/geist-mono", "tailwindcss"];

export function frontendNotices() {
  let root;
  return {
    name: "frontend-notices",
    apply: "build",
    configResolved(config) {
      root = config.root;
    },
    generateBundle: {
      order: "post",
      handler(_options, bundle) {
        const inventory = JSON.parse(bundle[licenseInventory].source);
        const sections = ["Third-party notices for the desktop frontend"];
        for (const { name, version } of [...inventory, ...stylePackages.map(name => ({ name }))]) {
          const dir = join(root, "node_modules", name);
          const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
          if (version && pkg.version !== version) throw new Error(`Cannot locate bundled ${name}@${version}`);
          const files = readdirSync(dir).filter(file => /^(licen[cs]e|notice|copying|copyright)([.-]|$)/i.test(file)).sort();
          if (!files.length) throw new Error(`Missing notice for ${name}@${pkg.version}`);
          sections.push(`${name} ${pkg.version} (${pkg.license})`);
          for (const file of files) {
            sections.push(readFileSync(join(dir, file), "utf8").trim());
          }
        }
        // Package this as a readable file beside the shell, outside its embedded web assets.
        const output = join(root, "build");
        mkdirSync(output, { recursive: true });
        writeFileSync(join(output, "third-party-frontend.txt"), sections.join("\n\n") + "\n");
        delete bundle[licenseInventory];
      },
    },
  };
}
