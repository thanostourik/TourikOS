case ":$PATH:" in
  *":$HOME/.cargo/bin:"*) ;;
  *) if [ -d "$HOME/.cargo/bin" ]; then PATH="$HOME/.cargo/bin:$PATH"; fi ;;
esac
