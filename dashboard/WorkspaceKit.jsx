import React, {useId, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import Icon from './Icons.jsx';

export function PageAction({children}) {
  const [slot, setSlot] = useState(null);
  useLayoutEffect(() => setSlot(document.getElementById('page-action')), []);
  return slot ? createPortal(children, slot) : null;
}

export function PageMeta({children}) {
  const [slot, setSlot] = useState(null);
  useLayoutEffect(() => setSlot(document.getElementById('page-meta')), []);
  return slot ? createPortal(children, slot) : null;
}

export function Drawer({title, onClose, busy = false, footer, children, className = ''}) {
  const pane = useRef(null);
  const id = useId();
  useLayoutEffect(() => {
    const dialog = pane.current;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialog.showModal();
    return () => {
      dialog.close();
      document.body.style.overflow = overflow;
    };
  }, []);
  return (
    <dialog ref={pane} className={'sf-drawer ' + className} aria-labelledby={id}
      onCancel={e => { e.preventDefault(); if (!busy) onClose(); }}
      onClick={e => { if (!busy && e.target === pane.current && e.clientX < pane.current.getBoundingClientRect().left) onClose(); }}>
      <header><h2 id={id}>{title}</h2>
        <button type="button" aria-label="Close drawer" disabled={busy} onClick={onClose}><Icon name="Close" /></button>
      </header>
      <div className="sf-drawer-body">{children}</div>
      {footer && <footer>{footer}</footer>}
    </dialog>
  );
}
