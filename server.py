import sys
import time
import logging
from concurrent import futures
import threading
import grpc
import game_pb2 as cf
import game_pb2_grpc as cf_grpc

ROWS = 6
COLS = 7
CONNECT_N = 4

DEFAULT_PORT = 50051

games = {}
next_game_id = 1
games_lock = threading.Lock()

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

class GameState:
    def __init__(self, game_id: int):
        self.id = game_id
        self.board = [[cf.MARK_UNSPECIFIED] * COLS for _ in range(ROWS)]
        self.moves = [] 
        self.turn = cf.MARK_RED 
        self.is_finished = False
        self.winner = cf.MARK_UNSPECIFIED 

    def _check_win(self, mark: cf.Mark) -> bool:
        for r in range(ROWS):
            for c in range(COLS - CONNECT_N + 1):
                if all(self.board[r][c+i] == mark for i in range(CONNECT_N)):
                    return True
        for r in range(ROWS - CONNECT_N + 1):
            for c in range(COLS):
                if all(self.board[r+i][c] == mark for i in range(CONNECT_N)):
                    return True
        for r in range(ROWS - CONNECT_N + 1):
            for c in range(COLS - CONNECT_N + 1):
                if all(self.board[r+i][c+i] == mark for i in range(CONNECT_N)):
                    return True
        for r in range(CONNECT_N - 1, ROWS):
            for c in range(COLS - CONNECT_N + 1):
                if all(self.board[r-i][c+i] == mark for i in range(CONNECT_N)):
                    return True
        return False

    def _is_board_full(self) -> bool:
        return all(self.board[0][c] != cf.MARK_UNSPECIFIED for c in range(COLS))

    def _is_column_full(self, col_index: int) -> bool:
        return self.board[0][col_index] != cf.MARK_UNSPECIFIED

    def _find_empty_row(self, col_index: int) -> int | None:
        for r in range(ROWS - 1, -1, -1):
            if self.board[r][col_index] == cf.MARK_UNSPECIFIED:
                return r
        return None

    def apply_move(self, move: cf.Move) -> tuple[bool, str]:
        if self.is_finished:
            return False, "Game is already finished."
        if move.mark != self.turn:
            return False, "Not player's turn."
        if not (1 <= move.column <= COLS):
            return False, f"Invalid column index {move.column}. Must be 1-{COLS}."

        col_index = move.column - 1

        if self._is_column_full(col_index):
            return False, f"Column {move.column} is full."

        row_index = self._find_empty_row(col_index)
        if row_index is None:
             return False, f"Column {move.column} is full (internal error)."

        self.board[row_index][col_index] = move.mark
        self.moves.append(move)

        if self._check_win(move.mark):
            self.is_finished = True
            self.winner = move.mark
        elif self._is_board_full():
            self.is_finished = True
        else:
            self.turn = cf.MARK_YELLOW if self.turn == cf.MARK_RED else cf.MARK_RED

        return True, ""

    def to_proto(self) -> cf.Game:
        game_proto = cf.Game(
            id=self.id,
            moves=self.moves,
            turn=self.turn,
            is_finished=self.is_finished
        )
        if self.is_finished and self.winner != cf.MARK_UNSPECIFIED:
            game_proto.winner = self.winner 
        return game_proto


class ConnectFourServicer(cf_grpc.ConnectFourServicer):

    def CreateGame(self, request: cf.CreateGameRequest, context) -> cf.Game:
        global next_game_id
        with games_lock:
            game_id = next_game_id
            next_game_id += 1
            new_game = GameState(game_id)
            games[game_id] = new_game
            logging.info(f"CreateGame request: Created game ID {game_id}")
            return new_game.to_proto()

    def GetGame(self, request: cf.GetGameRequest, context) -> cf.Game:
        game_id = request.game_id
        logging.info(f"GetGame request: Retrieving game ID {game_id}")
        with games_lock:
            game = games.get(game_id)
            if game is None:
                logging.error(f"GetGame error: Game ID {game_id} not found.")
                context.set_code(grpc.StatusCode.NOT_FOUND)
                context.set_details(f"Game with ID {game_id} not found.")
                return cf.Game()
            else:
                logging.info(f"GetGame success: Returned game ID {game_id}")
                return game.to_proto()

    def MakeMove(self, request: cf.MakeMoveRequest, context) -> cf.Game:
        game_id = request.game_id
        move = request.move
        logging.info(f"MakeMove request: Game ID {game_id}, Player {cf.Mark.Name(move.mark)}, Column {move.column}")

        with games_lock:
            game = games.get(game_id)

            if game is None:
                logging.error(f"MakeMove error: Game ID {game_id} not found.")
                context.set_code(grpc.StatusCode.NOT_FOUND)
                context.set_details(f"Game with ID {game_id} not found.")
                return cf.Game()

            if game.is_finished:
                logging.error(f"MakeMove error: Game ID {game_id} is already finished.")
                context.set_code(grpc.StatusCode.FAILED_PRECONDITION)
                context.set_details("Game is already finished.")
                return game.to_proto() 

            if move.mark != game.turn:
                 logging.error(f"MakeMove error: Game ID {game_id}. Not player {cf.Mark.Name(move.mark)}'s turn (it's {cf.Mark.Name(game.turn)}'s turn).")
                 context.set_code(grpc.StatusCode.FAILED_PRECONDITION)
                 context.set_details("Not player's turn.")
                 return game.to_proto()

            if not (1 <= move.column <= COLS):
                logging.error(f"MakeMove error: Game ID {game_id}. Invalid column {move.column}.")
                context.set_code(grpc.StatusCode.INVALID_ARGUMENT)
                context.set_details(f"Invalid column: {move.column}. Must be between 1 and {COLS}.")
                return game.to_proto()

            col_index = move.column - 1
            if game._is_column_full(col_index):
                logging.error(f"MakeMove error: Game ID {game_id}. Column {move.column} is full.")
                context.set_code(grpc.StatusCode.FAILED_PRECONDITION)
                context.set_details(f"Column {move.column} is full.")
                return game.to_proto()

            success, error_msg = game.apply_move(move)

            if not success:
                logging.error(f"MakeMove internal error: Game ID {game_id}. {error_msg}")
                context.set_code(grpc.StatusCode.INTERNAL)
                context.set_details(f"Internal server error applying move: {error_msg}")
                return game.to_proto()

            logging.info(f"MakeMove success: Game ID {game_id}. Move applied.")
            return game.to_proto()


def serve(port: int):
    # Start the gRPC server
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    cf_grpc.add_ConnectFourServicer_to_server(ConnectFourServicer(), server)
    address = f'0.0.0.0:{port}'
    server.add_insecure_port(address)
    server.start()
    logging.info(f"Server started. Listening on {address}")
    try:
        while True:
            time.sleep(86400)
    except KeyboardInterrupt:
        logging.info("Server stopping...")
        server.stop(0)
        logging.info("Server stopped.")

if __name__ == '__main__':
    logging.info(f"Starting server on default port {DEFAULT_PORT}")
    serve(DEFAULT_PORT)