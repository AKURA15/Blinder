// Managed by MeguriTTS

export default function (pi) {
    pi.on("message_end", async ({ message }) => {
        if (message.role !== "assistant" || ["aborted", "error"].includes(message.stopReason)) return;
        const content = message.content
            .filter((block) => block.type === "text")
            .map((block) => block.text)
            .join("\n\n");
        if (!content.trim()) return;

        try {
            const response = await fetch("http://127.0.0.1:__MEGURITTS_PORT__/hook/meguritts", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ hook_event_name: "AgentReply", content }),
                signal: AbortSignal.timeout(1000),
            });
            await response.body?.cancel();
        } catch {}
    });
}
