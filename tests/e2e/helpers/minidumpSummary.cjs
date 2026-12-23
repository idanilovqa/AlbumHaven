'use strict';

// The crash a Chrome minidump records, as three facts: the exception code, the module the faulting address is
// in, and the offset into that module. A dump holds the crashed process's memory, and this repository is public:
// a dump is read here and deleted, never attached or uploaded, and only this summary goes into a test's evidence.
const fs = require('node:fs');
const path = require('node:path');

const SIGNATURE = 0x504d444d; // 'MDMP'
const MODULE_LIST_STREAM = 4;
const EXCEPTION_STREAM = 6;
const MODULE_ENTRY_BYTES = 108;

function summarizeMinidump(bytes) {
  if (bytes.length < 32 || bytes.readUInt32LE(0) !== SIGNATURE) return { error: 'not a minidump' };
  const streamCount = bytes.readUInt32LE(8);
  const directory = bytes.readUInt32LE(12);
  const streams = new Map();
  for (let index = 0; index < streamCount; index += 1) {
    const entry = directory + index * 12;
    streams.set(bytes.readUInt32LE(entry), { size: bytes.readUInt32LE(entry + 4), rva: bytes.readUInt32LE(entry + 8) });
  }
  const exception = streams.get(EXCEPTION_STREAM);
  if (!exception) return { error: 'no exception stream' };
  // MINIDUMP_EXCEPTION_STREAM: ThreadId, alignment, then MINIDUMP_EXCEPTION (code, flags, record, address).
  const code = bytes.readUInt32LE(exception.rva + 8);
  const address = bytes.readBigUInt64LE(exception.rva + 24);
  const summary = { exception: `0x${code.toString(16).toUpperCase().padStart(8, '0')}`, module: null, offset: null };
  const modules = streams.get(MODULE_LIST_STREAM);
  if (!modules) return summary;
  const moduleCount = bytes.readUInt32LE(modules.rva);
  for (let index = 0; index < moduleCount; index += 1) {
    const entry = modules.rva + 4 + index * MODULE_ENTRY_BYTES;
    const base = bytes.readBigUInt64LE(entry);
    const size = BigInt(bytes.readUInt32LE(entry + 8));
    if (address < base || address >= base + size) continue;
    // MINIDUMP_STRING: a byte length, then UTF-16LE. Only the file name: a path can name the machine's folders.
    const nameRva = bytes.readUInt32LE(entry + 20);
    const name = bytes.toString('utf16le', nameRva + 4, nameRva + 4 + bytes.readUInt32LE(nameRva));
    // VS_FIXEDFILEINFO follows at entry + 24: signature, struct version, then the file version (MS, LS).
    const versionMs = bytes.readUInt32LE(entry + 32);
    const versionLs = bytes.readUInt32LE(entry + 36);
    summary.module = path.win32.basename(name);
    summary.moduleVersion = [versionMs >>> 16, versionMs & 0xffff, versionLs >>> 16, versionLs & 0xffff].join('.');
    summary.offset = `0x${(address - base).toString(16)}`;
    return summary;
  }
  summary.module = 'none (address outside every module)';
  return summary;
}

// Every dump in the folder, summarized and then deleted. A dump that cannot be read is named by its error only.
function summarizeAndRemoveDumps(directory) {
  const summaries = [];
  const visit = (folder) => {
    let entries;
    try {
      entries = fs.readdirSync(folder, { withFileTypes: true });
    } catch (error) {
      if (error.code === 'ENOENT') return;
      throw error;
    }
    for (const entry of entries) {
      const file = path.join(folder, entry.name);
      if (entry.isDirectory()) visit(file);
      else if (entry.name.endsWith('.dmp')) {
        try {
          summaries.push(summarizeMinidump(fs.readFileSync(file)));
        } catch (error) {
          summaries.push({ error: `unreadable: ${error.code || error.message}` });
        } finally {
          fs.rmSync(file, { force: true });
        }
      }
    }
  };
  visit(directory);
  return summaries;
}

module.exports = { summarizeAndRemoveDumps, summarizeMinidump };
