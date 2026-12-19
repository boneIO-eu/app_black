#!/usr/bin/env node
// Copies the panel-to-docs map owned by the website repo into the panel.
// Usage: node scripts/sync-panel-help.cjs [path-to-website2]
const fs = require('fs');
const path = require('path');

const site = path.resolve(process.argv[2] || path.join(__dirname, '../../../../website2'));
const from = path.join(site, 'content/docs/black/panel-help.json');
const to = path.join(__dirname, '../src/docs/panelHelp.json');

if (!fs.existsSync(from)) {
  console.error(`not found: ${from}`);
  process.exit(1);
}
JSON.parse(fs.readFileSync(from, 'utf8'));
fs.copyFileSync(from, to);
console.log(`${from} -> ${to}`);
