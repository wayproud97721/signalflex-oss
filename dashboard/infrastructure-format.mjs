export const fmtPct=v=>Number.isFinite(v)?v.toFixed(1)+'%':'—';
export const fmtRate=v=>!Number.isFinite(v)?'—':v>=1e6?(v*8/1e6).toFixed(1)+' Mbit/s':(v*8/1e3).toFixed(0)+' kbit/s';
export const fmtMem=v=>!Number.isFinite(v)?'—':v>=1e9?(v/1e9).toFixed(2)+' GB':Math.round(v/1e6)+' MB';
