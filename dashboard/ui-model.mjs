export function invitationPayload({email,name,role,hours,accounts}){return {email:email.trim(),display_name:name.trim(),role,expires_hours:Number(hours),account_ids:role==='manager'?accounts.map(Number):[]}}
export function invitationState(item,now=Date.now()){return item.consumed_at?'Accepted':item.revoked_at?'Revoked':Date.parse(item.expires_at)<=now?'Expired':'Pending'}
export function receiptIds(value){const parts=value.split(',').map(v=>v.trim());if(parts.some(v=>!/^\d+$/.test(v)))throw new Error('Enter positive message IDs separated by commas.');const ids=parts.map(Number);if(ids.some(v=>!Number.isSafeInteger(v)||v<1)||new Set(ids).size!==ids.length)throw new Error('Message IDs must be positive, unique whole numbers.');return ids}
export function membershipAction(user){if(user.role==='owner')return null;return user.active?'suspend':user.suspended?'restore':'invite'}
export function apiErrorMessage(data,status){if(typeof data?.detail==='string')return data.detail;if(Array.isArray(data?.detail)){const fields=[...new Set(data.detail.flatMap(item=>Array.isArray(item.loc)?item.loc.filter(part=>typeof part==='string'&&part!=='body'):[]))];return 'Check '+(fields.length?fields.join(', '):'the submitted fields')+' and try again.'}return status===401?'Your session has expired. Sign in again.':'Request failed ('+status+'). Please try again.'}

export function loginCodeInstruction(method){return method==='app'?'Check Telegram on your other logged-in phone or desktop. Open the official Telegram service chat for the login code; this is not an SMS.':method==='sms'?'Check SMS on the phone number you entered, including blocked or filtered messages.':method==='email'?'Check the login email configured in Telegram, including spam or filtered messages.':method==='flash_call'?'Telegram will make a short call. Use the calling phone number as the code; follow the official Telegram instructions.':method==='missed_call'?'Telegram will make a missed call. Use the requested final digits of the calling number; follow the official Telegram instructions.':method==='call'?'Telegram will call the phone number you entered. Listen for the login code.':'Telegram did not identify the delivery method. Check the official Telegram service chat on logged-in devices and the phone you entered.'}
export function loginRetrySeconds(deadline,now){return Math.max(0,Math.ceil((deadline-now)/1000))}
export function monitoringPages(role){const scoped=['Accounts','Sources','Delivery','History','Edits','Recovery','Settings','Team'];return role==='owner'?['Overview','Destinations','Bot',...scoped,'Alerts','Audit','Infrastructure','Archive','AI']:role==='manager'?[...scoped,'Infrastructure']:role==='member'?scoped:[]}
export function canReconcile(role){return role==='owner'}
export const retiredRouteError='Configuration changed; automatic replay prohibited';
export function isRetiredDelivery(row){return row.status==='failed'&&row.last_error===retiredRouteError}
export function deliveryDisplayStatus(row,now=Date.now()){return row.status==='pending'&&row.attempt_count>0&&Date.parse(row.next_attempt_at)>now?'retry scheduled':String(row.status??'unknown').replaceAll('_',' ')}

export function canResendLogin(delivery,step,now=Date.now()){return step==='code'&&delivery?.can_resend===true&&['app','sms','call','email','flash_call','missed_call'].includes(delivery.next_delivery_method)&&loginRetrySeconds(delivery.retryDeadline,now)===0&&now<delivery.expiresDeadline}

// HTML patterns use Unicode sets. A literal hyphen inside a class needs escaping.
export const accountLabelPattern = '(?:[A-Za-z0-9_]|-)+';

const sections = [
  ['Dashboard', ['Overview']],
  ['Automation', ['Accounts', 'Sources', 'Bot', 'Destinations']],
  ['AI', ['AI']],
  ['Messages & delivery', ['Delivery', 'History', 'Edits', 'Recovery']],
  ['Settings', ['Settings', 'Team', 'Alerts', 'Audit', 'Infrastructure', 'Archive']],
];

export function workspaceSections(visiblePages) {
  return sections.map(([name, pages]) => ({
    name, pages: pages.filter(page => visiblePages.includes(page)),
  })).filter(section => section.pages.length);
}
