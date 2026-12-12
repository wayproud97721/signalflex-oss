import React, {useState} from 'react';
import {Drawer} from './WorkspaceKit.jsx';
import PasswordField from './PasswordField.jsx';
import {request} from './api.js';

export default function ProfileSecurity({change, token, onClose}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState('');
  const title = change ? 'Change password' : 'Sign out other devices';
  async function submit(e) {
    e.preventDefault();
    const form = e.currentTarget;
    const body = Object.fromEntries(new FormData(form));
    setError('');
    if (change && body.new_password !== body.confirm_password) {
      setError('Passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      const saved = await request(token,change?'auth/password':'auth/logout-others','POST',body);
      form.reset();
      setResult(change?'Password changed. Other devices are signed out.':
        saved.revoked?'Other devices are signed out.':'No other active sessions.');
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return <Drawer title={title} busy={busy} onClose={onClose}>
    {result ? <div className="account-security"><p role="status">{result}</p><button onClick={onClose}>Done</button></div> :
      <form className="account-security" onSubmit={submit}>
        <p>{change?'Changing your password signs out all other devices.':'Only this browser session will stay signed in.'}</p>
        <label>Current password<PasswordField field="current password" name="current_password" autoComplete="current-password" required maxLength={128}/></label>
        {change && <>
          <label>New password<PasswordField field="new password" name="new_password" autoComplete="new-password" required minLength={8} maxLength={128} placeholder="At least 8 characters"/></label>
          <label>Confirm new password<PasswordField field="confirmation" name="confirm_password" autoComplete="new-password" required minLength={8} maxLength={128}/></label>
        </>}
        {error&&<p role="alert" className="error">{error}</p>}
        <div className="security-actions"><button type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button className="primary" disabled={busy}>{busy?'Saving…':title}</button></div>
      </form>}
  </Drawer>
}
