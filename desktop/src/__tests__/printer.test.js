'use strict';
// Run: node --test desktop/src/__tests__/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const { psQuote, windowsInstallScript, windowsUninstallScript, PRINTER_NAME } = require('../printer');

test('psQuote escapes single quotes', () => {
  assert.equal(psQuote("C:\\Users\\O'Brien\\spool"), "'C:\\Users\\O''Brien\\spool'");
});

test('install script adds port, driver and printer with quoted values', () => {
  const s = windowsInstallScript("C:\\Users\\O'Brien\\AppData\\spool\\folio-print.ps");
  assert.match(s, /Add-PrinterPort -Name 'C:\\Users\\O''Brien\\AppData\\spool\\folio-print\.ps'/);
  assert.match(s, /Add-PrinterDriver -Name 'Microsoft PS Class Driver'/);
  assert.match(s, new RegExp(`Add-Printer -Name '${PRINTER_NAME}'`));
});

test('uninstall script removes printer then port', () => {
  const s = windowsUninstallScript('C:\\spool\\folio-print.ps');
  assert.ok(s.indexOf('Remove-Printer') < s.indexOf('Remove-PrinterPort'));
});
