import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h } from "vue";
import AnswerPanel from "../src/components/AnswerPanel.vue";
import { provideDashboard } from "../src/composables/dashboardContext";
import { useDashboard } from "../src/composables/useDashboard";
import type { Payload } from "../src/types/api";

const cleanups: (() => void)[] = [];
afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function answerPanel() {
  const dashboard = useDashboard();
  const wrapper: VueWrapper = mount(
    defineComponent({
      setup() {
        provideDashboard(dashboard);
        return () => h(AnswerPanel);
      },
    }),
  );
  cleanups.push(() => {
    wrapper.unmount();
    dashboard.actions.dispose();
  });
  return { ...dashboard, wrapper };
}

describe("answer outcome labels", () => {
  it("marks operator-approved releases and keeps the policy unqualified", async () => {
    const { state, wrapper } = answerPanel();
    state.run = { status: "answered", qualification: "operator_approved", answer: "Released by operator" };
    await flushPromises();
    const label = wrapper.get("#operator-approved-label");
    expect(label.text()).toContain("Operator-approved release");
    expect(label.text()).toContain("remains unqualified");
    expect(wrapper.get("#run-meta").text()).not.toContain("Checks passed");
  });

  it("separates an evidence abstention from a technical failure", async () => {
    const { state, wrapper } = answerPanel();
    state.run = { status: "abstained" };
    await flushPromises();
    const abstained = wrapper.get(".answer-state");
    expect(abstained.text()).toContain("did not support a releasable answer");
    expect(abstained.classes()).not.toContain("error");

    state.run = { status: "failed" };
    await flushPromises();
    const failed = wrapper.get(".answer-state");
    expect(failed.text()).toContain("could not be verified");
    expect(failed.text()).toContain("does not mean the documents lack the answer");
    expect(failed.classes()).toContain("error");
  });

  it("shows a server failure message as literal text", async () => {
    const { state, wrapper } = answerPanel();
    state.run = { status: "failed", message: "<b>Verifier timed out</b>" };
    await flushPromises();
    expect(wrapper.get(".answer-state p").text()).toBe("<b>Verifier timed out</b>");
    expect(wrapper.find(".answer-state b").exists()).toBe(false);
  });

  it.each([
    {
      name: "offers release for an unqualified shadow run to a signed-in server operator",
      run: { status: "shadow", code: "policy_not_qualified" },
      token: "operator",
      credentials: "server" as const,
      label: "Release with operator approval",
    },
    {
      name: "offers revoke for an operator-approved answer",
      run: { status: "answered", qualification: "operator_approved", answer: "Text" },
      token: "operator",
      credentials: "server" as const,
      label: "Revoke operator release",
    },
    {
      name: "hides release without an operator token",
      run: { status: "shadow", code: "policy_not_qualified" },
      token: "",
      credentials: "server" as const,
      label: null,
    },
    {
      name: "hides release when the workspace uses browser keys",
      run: { status: "shadow", code: "policy_not_qualified" },
      token: "operator",
      credentials: "browser" as const,
      label: null,
    },
    {
      name: "hides release for a shadow run with another reason",
      run: { status: "shadow", code: "verification_failed" },
      token: "operator",
      credentials: "server" as const,
      label: null,
    },
    {
      name: "hides revoke for an automatically verified answer",
      run: { status: "answered", qualification: "verified", answer: "Text" },
      token: "operator",
      credentials: "server" as const,
      label: null,
    },
  ])("$name", async ({ run, token, credentials, label }) => {
    const { state, wrapper } = answerPanel();
    state.token = token;
    state.status = { credentials };
    state.run = run as Payload;
    await flushPromises();
    const action = wrapper.find("#operator-release-action");
    expect(action.exists()).toBe(label !== null);
    if (label) expect(action.text()).toBe(label);
  });
});

describe("server upload rejections", () => {
  function json(status: number, body: unknown, headers: Record<string, string> = {}) {
    return new Response(JSON.stringify(body), { status, headers });
  }

  it.each([
    { status: 413, body: { detail: "Upload exceeds the configured limit.", code: "upload_too_large" } },
    { status: 422, body: { detail: "The PDF has no extractable text.", code: "invalid_data" } },
    {
      status: 429,
      body: { detail: "Too many requests. Retry later.", code: "rate_limited" },
      headers: { "Retry-After": "20" },
    },
  ])("shows the server's $status message and continues the batch", async ({ status, body, headers }) => {
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string, init?: RequestInit) => {
        if (path === "/api/documents" && init?.method === "POST") {
          posts += 1;
          return Promise.resolve(posts === 1 ? json(status, body, headers) : json(202, { duplicate: true }));
        }
        return Promise.resolve(json(200, { documents: [], runs: [], mode: "mock" }));
      }),
    );
    const { state, actions } = useDashboard();
    cleanups.push(actions.dispose);
    await actions.uploadFiles([new File(["a"], "first.txt"), new File(["b"], "second.md")]);
    expect(posts).toBe(2);
    const first = state.uploads.find((upload) => upload.name === "first.txt");
    const second = state.uploads.find((upload) => upload.name === "second.md");
    expect(first).toMatchObject({ error: true, status: body.detail });
    expect(second).toMatchObject({ error: false, status: "Already uploaded" });
    expect(state.uploading).toBe(false);
  });

  it("reports an unreadable gateway error without leaking the response body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string, init?: RequestInit) =>
        Promise.resolve(
          path === "/api/documents" && init?.method === "POST"
            ? new Response("<html>upstream internal-host-7 failed</html>", { status: 502 })
            : json(200, { documents: [], runs: [], mode: "mock" }),
        ),
      ),
    );
    const { state, actions } = useDashboard();
    cleanups.push(actions.dispose);
    await actions.uploadFiles([new File(["a"], "source.txt")]);
    expect(state.uploads[0]?.error).toBe(true);
    expect(state.uploads[0]?.status).toContain("502");
    expect(state.uploads[0]?.status).not.toContain("internal-host-7");
    expect(state.uploading).toBe(false);
  });
});
