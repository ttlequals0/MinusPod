import { login, ApiError } from '../api.js';
import { button, duration, errorLine, field, h, input, logo, whileBusy } from '../ui.js';

export function mountLogin(root, onSuccess) {
  const password = input({ type: 'password', autocomplete: 'current-password', required: true, placeholder: 'Password' });
  const error = errorLine();
  const submit = button('Sign in', { variant: 'primary', type: 'submit', large: true });
  let timer = null;
  function countdown(seconds) {
    let left = seconds;
    submit.disabled = true;
    const tick = () => {
      if (left <= 0) {
        clearInterval(timer);
        submit.disabled = false;
        error.hidden = true;
        return;
      }
      error.textContent = `Too many attempts. Try again in ${duration(left)}.`;
      left -= 1;
    };
    clearInterval(timer);
    tick();
    timer = setInterval(tick, 1000);
  }
  const form = h('form', { class: 'stack', novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    error.hidden = true;
    if (!password.value) {
      error.textContent = 'Enter the dashboard password.';
      error.hidden = false;
      password.focus();
      return;
    }
    try {
      await whileBusy([submit, password], () => login(password.value));
      password.value = '';
      onSuccess();
    } catch (err) {
      error.hidden = false;
      if (err instanceof ApiError && err.code === 'too_many_attempts') {
        countdown(err.retryAfter || 30);
      } else {
        error.textContent = failureText(err);
        password.select();
      }
    }
  } },
  loginField(password),
  error,
  submit);
  root.replaceChildren(h('main', { class: 'login' },
    h('div', { class: 'card login-card' },
      h('img', { class: 'login-icon', src: 'img/admin-logo.svg', alt: '', width: 512, height: 512 }),
      h('span', { class: 'brand brand-large' }, logo('MinusPod')),
      h('h1', { class: 'sr-only', text: 'Sign in', tabindex: -1 }),
      h('p', { class: 'muted login-intro', text: 'Enter password to continue' }),
      form)));
  password.focus();
}

function loginField(password) {
  const wrap = field('login-password', 'Password', password);
  wrap.querySelector('label').classList.add('sr-only');
  return wrap;
}

function failureText(err) {
  if (err instanceof ApiError && err.code === 'invalid_password') return 'That password is not right.';
  return 'Could not sign in. Try again.';
}
