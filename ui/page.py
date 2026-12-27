"""The chat page. Streamlit runs this whole file again after every click."""

import asyncio
import json
from collections.abc import Coroutine
from typing import Any

import httpx2
import streamlit as st
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from mcp.client.oauth import AuthorizationRequiredError
from openrouter.errors import OpenRouterError

from agent import conversations
from agent.chat import printable
from agent.conversations import ApprovalOutdated, ConversationBusy, View
from agent.db import ConversationNotFound, create_conversation, list_conversations
from ui import sessions

PROBLEMS = {
    AuthorizationRequiredError: "Your sign-in was refused. Sign out, then sign in again.",
    OpenRouterError: "The AI model did not answer. Try again in a moment.",
    httpx2.TransportError: "Lost the connection to a service. Is the MCP server running?",
    ConversationNotFound: "Conversation not found.",
    ApprovalOutdated: "That question was already answered. This is the latest state.",
    ConversationBusy: "Finish the current step first.",
}


def link(address: str, text: str) -> None:
    # Streamlit's own links open a new tab, which would leave a signed-out page behind.
    st.html(f'<a href="{address}">{text}</a>')


def show_text(text: str) -> None:
    # The browser loads images by itself, so a tricked model could leak data in an image address.
    st.markdown(text.replace("![", "!\\["))


def find_problem(error: BaseException) -> str | None:
    """The MCP client can wrap errors in groups, so look inside them."""
    if isinstance(error, BaseExceptionGroup):
        return next((p for e in error.exceptions if (p := find_problem(e))), None)
    return next((text for kind, text in PROBLEMS.items() if isinstance(error, kind)), None)


def run(action: Coroutine[Any, Any, View]) -> None:
    """Do one thing with the conversation, and remember what to show next."""
    st.session_state.view = None  # if this fails, the saved state is loaded again
    st.session_state.problem = None
    try:
        with st.spinner("Working..."):
            st.session_state.view = asyncio.run(action)
    except Exception as error:
        problem = find_problem(error)
        if problem is None:
            raise
        st.session_state.problem = problem


def open_conversation(conversation_id: str | None) -> None:
    st.session_state.conversation_id = conversation_id
    st.session_state.view = None
    st.session_state.problem = None


def show_sidebar(user_id: str) -> None:
    with st.sidebar:
        st.button("New conversation", on_click=open_conversation, args=(None,), type="primary")
        for conversation in list_conversations(user_id):
            st.button(
                conversation.title or "Untitled",
                key=f"open-{conversation.id}",
                on_click=open_conversation,
                args=(conversation.id,),
                type="tertiary",
            )
        st.divider()
        link("/logout", "Sign out")


def show_messages(view: View) -> None:
    for message in view.messages:
        if isinstance(message, HumanMessage):
            with st.chat_message("user"):
                show_text(message.text)
        elif isinstance(message, AIMessage):
            with st.chat_message("assistant"):
                if message.text:
                    show_text(message.text)
                for call in message.tool_calls:
                    with st.expander(f"Tool call: {call['name']}"):
                        st.code(json.dumps(call["args"], indent=2), language="json")
        elif isinstance(message, ToolMessage):
            failed = message.status == "error"
            with st.expander(f"{'Not done' if failed else 'Result'}: {message.name or 'tool'}"):
                st.code(printable(message.text), language=None, wrap_lines=True)


def show_approval(view: View) -> list[bool] | None:
    """Show each write with two buttons. Returns the answers once every write has one."""
    answers = st.session_state.setdefault(f"answers-{view.approval_id}", {})
    for position, write in enumerate(view.writes):
        with st.container(border=True):
            st.markdown("**Approval needed**")
            st.text(write["tool"])
            for name, value in write["arguments"].items():
                st.caption(name)
                st.code(printable(str(value)), language=None, wrap_lines=True)
            if write["details"]:
                st.caption("candidates")
                st.code(printable("\n".join(write["details"])), language=None, wrap_lines=True)
            if position in answers:
                st.text("Approved" if answers[position] else "Declined")
                continue
            key = f"{view.approval_id}-{position}"
            approve, decline = st.columns(2)
            if approve.button("Approve", key=f"approve-{key}", type="primary", width="stretch"):
                answers[position] = True
                st.rerun()
            if decline.button("Decline", key=f"decline-{key}", width="stretch"):
                answers[position] = False
                st.rerun()
    if len(answers) < len(view.writes):
        return None
    return [answers[position] for position in range(len(view.writes))]


def main() -> None:
    st.set_page_config(page_title="Recruiting assistant")
    st.title("Recruiting assistant")

    try:
        token = sessions.access_token_for(st.context.cookies.get("session"))
    except httpx2.TransportError:
        st.error("Cannot reach the sign-in service. Reload the page to try again.")
        return
    if token is None:
        st.write("Sign in to search candidates and prepare messages.")
        link("/login", "Sign in")
        return

    user_id = conversations.user_id_from(token)
    conversation_id = st.session_state.setdefault("conversation_id", None)
    show_sidebar(user_id)

    if conversation_id and st.session_state.get("view") is None:
        previous_problem = st.session_state.get("problem")
        run(conversations.load(token, conversation_id))
        st.session_state.problem = st.session_state.problem or previous_problem
    view: View | None = st.session_state.get("view")

    if view:
        show_messages(view)
    if problem := st.session_state.get("problem"):
        st.error(problem)

    if view and view.approval_id:
        answers = show_approval(view)
        if answers is not None:
            # Forget them first, so a failure asks again instead of resubmitting in a loop.
            del st.session_state[f"answers-{view.approval_id}"]
            run(conversations.decide(token, conversation_id, view.approval_id, answers))
            st.rerun()
    elif view and view.unfinished:
        st.warning("The last step was interrupted. Continuing will not repeat a finished write.")
        if st.button("Continue"):
            run(conversations.finish(token, conversation_id))
            st.rerun()
    elif conversation_id is None or view:
        if question := st.chat_input("Ask about candidates, or ask me to send something"):
            if conversation_id is None:
                conversation_id = create_conversation(user_id, question)
                st.session_state.conversation_id = conversation_id
            with st.chat_message("user"):
                show_text(question)
            run(conversations.ask(token, conversation_id, question))
            st.rerun()


main()
