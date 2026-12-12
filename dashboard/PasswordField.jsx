import React, {useId, useState} from 'react';
import './password-field.css';

export default function PasswordField({id, field='password', disabled, ...props}) {
  const [visible, setVisible] = useState(false);
  const generated = useId();
  const control = id || generated;
  return <span className="secret-control">
    <input {...props} id={control} disabled={disabled} type={visible ? 'text' : 'password'} />
    <button type="button" aria-controls={control} aria-label={(visible?'Hide ':'Show ')+field}
      disabled={disabled} onClick={() => setVisible(v=>!v)}>
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
        <path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/><circle cx="12" cy="12" r="3"/>
        {visible&&<path d="M3 3L21 21"/>}
      </svg>
    </button>
  </span>
}
