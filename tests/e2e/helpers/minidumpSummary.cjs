'use strict';

// The crash a Chrome minidump records: the exception code, the module and offset of the faulting address, and the
// module and offset of each frame on the crashing thread's stack. A dump holds the crashed process's memory, and
// this repository is public: a dump is read here and deleted, never attached or uploaded, and only this summary
// goes into a test's evidence. It names modules by file name, never by path, and repeats no stack value that does
// not point into a module.
const fs = require('node:fs');
const path = require('node:path');

const SIGNATURE = 0x504d444d; // 'MDMP'
const THREAD_LIST_STREAM = 3;
const MODULE_LIST_STREAM = 4;
const EXCEPTION_STREAM = 6;
const MODULE_ENTRY_BYTES = 108;
const THREAD_ENTRY_BYTES = 48;
const CONTEXT_X64_RSP = 0x98;
const STACK_FRAME_LIMIT = 64;

// How an error is named in a public log: by its code, else its class. Its message can hold a full local path.
function errorLabel(error) {
  return String(error?.code || error?.name || 'Error');
}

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
  if (!streams.has(MODULE_LIST_STREAM)) return summary;
  const modules = readModules(bytes, streams.get(MODULE_LIST_STREAM));
  const faulting = modules.find(({ base, end }) => address >= base && address < end);
  if (faulting) {
    summary.module = faulting.name;
    summary.moduleVersion = faulting.version;
    summary.offset = `0x${(address - faulting.base).toString(16)}`;
  } else summary.module = 'none (address outside every module)';
  const stack = crashingThreadStack(bytes, streams.get(THREAD_LIST_STREAM), exception.rva, modules);
  if (stack) summary.stack = stack;
  return summary;
}

function readModules(bytes, modules) {
  const read = [];
  const moduleCount = bytes.readUInt32LE(modules.rva);
  for (let index = 0; index < moduleCount; index += 1) {
    const entry = modules.rva + 4 + index * MODULE_ENTRY_BYTES;
    const base = bytes.readBigUInt64LE(entry);
    const end = base + BigInt(bytes.readUInt32LE(entry + 8));
    // MINIDUMP_STRING: a byte length, then UTF-16LE. Only the file name: a path can name the machine's folders.
    const nameRva = bytes.readUInt32LE(entry + 20);
    const name = bytes.toString('utf16le', nameRva + 4, nameRva + 4 + bytes.readUInt32LE(nameRva));
    // VS_FIXEDFILEINFO follows at entry + 24: signature, struct version, then the file version (MS, LS).
    const versionMs = bytes.readUInt32LE(entry + 32);
    const versionLs = bytes.readUInt32LE(entry + 36);
    const version = [versionMs >>> 16, versionMs & 0xffff, versionLs >>> 16, versionLs & 0xffff].join('.');
    read.push({ base, end, name: path.win32.basename(name), version });
  }
  return read;
}

// The crashing thread's stack, innermost first, as "module+0xoffset". A dump has no unwind tables, so this is a stack
// scan: each stack word that points into a module. Every return address is among them, and so can be a leftover of
// an earlier call or a pointer to a module's data; the module's symbols tell which is which.
function crashingThreadStack(bytes, threads, exceptionRva, modules) {
  if (!threads) return null;
  const crashedThread = bytes.readUInt32LE(exceptionRva);
  const threadCount = bytes.readUInt32LE(threads.rva);
  for (let index = 0; index < threadCount; index += 1) {
    const entry = threads.rva + 4 + index * THREAD_ENTRY_BYTES;
    if (bytes.readUInt32LE(entry) !== crashedThread) continue;
    // MINIDUMP_THREAD: the stack's address at 24, its byte length at 32 and its place in the dump at 36.
    const start = bytes.readBigUInt64LE(entry + 24);
    const length = bytes.readUInt32LE(entry + 32);
    const rva = bytes.readUInt32LE(entry + 36);
    // The exception stream ends with the crashed thread's context (its byte length at 160, its place at 164). Its
    // stack pointer is where the live stack begins; what the dump holds below it is no longer in use.
    const contextBytes = bytes.readUInt32LE(exceptionRva + 160);
    const stackPointer = contextBytes >= CONTEXT_X64_RSP + 8
      ? bytes.readBigUInt64LE(bytes.readUInt32LE(exceptionRva + 164) + CONTEXT_X64_RSP) : start;
    const live = stackPointer > start && stackPointer < start + BigInt(length) ? Number(stackPointer - start) : 0;
    const frames = [];
    for (let at = live; at + 8 <= length && frames.length < STACK_FRAME_LIMIT; at += 8) {
      const word = bytes.readBigUInt64LE(rva + at);
      const module = modules.find(({ base, end }) => word >= base && word < end);
      if (module) frames.push(`${module.name}+0x${(word - module.base).toString(16)}`);
    }
    return frames;
  }
  return null;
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
          summaries.push({ error: `unreadable: ${errorLabel(error)}` });
        } finally {
          fs.rmSync(file);
        }
      }
    }
  };
  visit(directory);
  return summaries;
}

module.exports = { errorLabel, summarizeAndRemoveDumps, summarizeMinidump };
