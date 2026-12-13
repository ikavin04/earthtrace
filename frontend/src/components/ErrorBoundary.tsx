"use client";

import React from "react";

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      message: error?.message || "Unexpected rendering failure.",
    };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div role="alert" className="banner banner-danger" style={{ margin: 24 }}>
          <strong>Interface Error</strong>
          <p style={{ margin: "6px 0 10px" }}>{this.state.message}</p>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => this.setState({ hasError: false, message: "" })}
          >
            Recover view
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
