"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("majelisDesktop", {
    isDesktop: true,
    platform: process.platform,
    preparePartition: (accountId) => ipcRenderer.invoke("majelis:prepare-account-partition", String(accountId || "")),
    reloadPartition: (accountId) => ipcRenderer.invoke("majelis:reload-partition", String(accountId || "")),
    syncPartitionCookies: (accountId) => ipcRenderer.invoke("majelis:sync-partition-cookies", String(accountId || "")),
});
