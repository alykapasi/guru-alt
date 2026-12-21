# The five-minute walkthrough

The question this answers: **can a new learner say, within five minutes, what Guru thinks they know
and why?** Run it on a real build, with real models, as somebody who has never seen Guru. Better
still, sit beside somebody who hasn't, and don't help.

The automated journey (`frontend/e2e/welcome.spec.ts`) already proves the path works with stand-in
models. This is for what it can't judge: whether the words make sense, and whether the wait is
bearable.

## Before you start (not part of the five minutes)

1. Start the API, the worker and the web app as in [RUNBOOK §1](RUNBOOK.md), with a real model for
   `FAST` and `SMART`. The stand-in models answer in canned sentences and will tell you nothing.
2. Open the web app in a **new private window**. Guru explains each thing once per browser, so a
   window you have used before will skip the explanations.
3. Sign in as somebody new. On a development build, open the browser console on the sign-in page,
   run this with any address you have not used, then reload:

   ```js
   await fetch("http://localhost:8000/api/v1/auth/dev-login", {
     method: "POST", credentials: "include",
     headers: { "Content-Type": "application/json" },
     body: JSON.stringify({ email: "walkthrough-1@example.com" }),
   });
   ```

4. Pick something you half know. Start a timer when you press the first button.

## The walk

| Time | Do this | You should see | Fails if |
|---|---|---|---|
| 0:00 | Press **Start your first lesson** and say what you want to learn | One question about what you want, not a survey | It asks about learning styles, or you can't tell what to type |
| 0:45 | Agree the goal with **Looks good** | "Question 1", and a short note on why Guru asks | You wait more than about 20 seconds with nothing explaining why |
| 1:00 | Answer honestly. Say you don't know one if you don't | At most five questions, then one line on where you're starting and why | The questions feel like a test, or the starting point is plainly wrong |
| 2:15 | Read the idea. Choose **Let me try first** or **Show me an example** | One short block at a time, with equations drawn properly | You meet a wall of text, or see raw `$` or `\frac` |
| 3:00 | Answer the "Your turn" question | A result naming the idea, where it stands now, and one line saying why | You can't say what changed, or the reason reads like jargon |
| 3:45 | Read **Here's what I noticed**, then open **Progress** and press the idea you answered | The same state and the same reason as on the result, and words for how sure Guru is | The two disagree, or an idea you never answered looks measured |
| 4:30 | Close the window, or look away | | |

## The three questions

Without looking at the screen, say out loud:

1. What does Guru think you know so far?
2. Why does it think that?
3. What would you do next?

It passes if all three answers are right and none took a guess. Then look back and check two things:
could you tell "not checked yet" from "needs work", and "just a guess" from something you had
answered?

## If you have two more minutes

- On Today, try **Let me teach it** and explain the idea back. It should be marked like any answer.
- Ask for something long in a chat. A long reply should stop after its first part and offer
  **Keep going**.
- Open the finished lesson on a phone. There should be one main button, and it should do something.

## What happened

Add a row each time, including when it goes well. Write what you saw at the moment it went wrong, not
the fix.

| Date | Who (new to Guru?) | Subject | Time to the result | The three questions (right / wrong) | Where it failed |
|---|---|---|---|---|---|
| | | | | | |
