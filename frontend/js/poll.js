// Feedback poll after level 3: a 1–5 rating for the presentation and for the game, plus an
// optional comment. The host sees the answers without nicknames.

import { el } from './dashboard.js';

const QUESTIONS = [
  ['presentation', 'The presentation'],
  ['game', 'The game'],
];
const COMMENT_MAX = 1000;

let send = () => {};
let box = null;   // the poll that is on screen now (results or waiting)

export function setupPoll(sendFn) {
  send = sendFn;
}

// `feedback` is {answer: null | {presentation, game, comment}}, or missing when there's no poll.
export function renderPoll(target, feedback) {
  if (!feedback) {
    target.hidden = true;
    target.replaceChildren();
    if (box === target) box = null;
    return;
  }
  box = target;
  target.hidden = false;
  if (feedback.answer) showThanks(feedback.answer);
  else showForm({});
}

// The server confirmed the answer was saved.
export function pollSaved(feedback) {
  if (box && feedback?.answer) showThanks(feedback.answer);
}

function showForm(answer) {
  const picked = { presentation: answer.presentation ?? null, game: answer.game ?? null };
  const submit = el('button', 'btn-primary send', 'Send feedback');
  submit.type = 'submit';
  const update = () => { submit.disabled = !(picked.presentation && picked.game); };

  const rows = QUESTIONS.map(([key, label]) => {
    const scale = el('div', 'scale');
    scale.setAttribute('role', 'group');
    scale.setAttribute('aria-label', `${label}, 1 is poor and 5 is great`);
    const buttons = [1, 2, 3, 4, 5].map((n) => {
      const b = el('button', null, String(n));
      b.type = 'button';
      b.onclick = () => {
        picked[key] = n;
        buttons.forEach((x, i) => {
          x.classList.toggle('on', i + 1 === n);
          x.setAttribute('aria-pressed', String(i + 1 === n));
        });
        update();
      };
      b.classList.toggle('on', picked[key] === n);
      b.setAttribute('aria-pressed', String(picked[key] === n));
      return b;
    });
    scale.append(el('small', null, 'Poor'), ...buttons, el('small', null, 'Great'));
    const row = el('div', 'q');
    row.append(el('span', null, label), scale);
    return row;
  });

  const comment = el('textarea');
  comment.id = 'poll-comment';
  comment.rows = 3;
  comment.maxLength = COMMENT_MAX;
  comment.placeholder = 'What worked, what was confusing, what would you change?';
  comment.value = answer.comment ?? '';
  const commentLabel = el('label', null, 'Anything else? (optional)');
  commentLabel.htmlFor = comment.id;

  const form = el('form');
  form.append(
    el('h3', null, 'How did we do?'),
    el('p', 'muted', 'Rate the presentation and the game. Your answers are anonymous: the host doesn\'t see your nickname.'),
    ...rows, commentLabel, comment, submit,
  );
  form.onsubmit = (e) => {
    e.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    submit.textContent = 'Sending…';
    send({ type: 'feedback', ...picked, comment: comment.value.trim().slice(0, COMMENT_MAX) });
  };
  update();
  box.replaceChildren(form);
}

function showThanks(answer) {
  const again = el('button', 'btn-ghost', 'Change my answers');
  again.type = 'button';
  again.onclick = () => showForm(answer);
  const summary = QUESTIONS.filter(([key]) => answer[key])
    .map(([key, label]) => `${label}: ${answer[key]}/5`).join(' · ');
  box.replaceChildren(
    el('h3', null, 'Thanks for your feedback!'),
    el('p', 'muted', summary),
    again,
  );
}
